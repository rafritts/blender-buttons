"""Scene tree (with visibility flags & GN instance counts), status, ping, new, delete, visibility."""

import collections
import math
import os
from collections import Counter

import bpy
import mathutils

from . import inspect_render, state
from .common import (
    eval_world_bbox,
    evaluated_instance_counts,
    find_layer_collection,
    is_collection_instance,
    iter_world_meshes,
    linked_status,
    modifier_stack,
    set_collection_excluded,
    split_target_names,
    world_bbox,
)


def get_scene_tree(params=None):
    """Outliner tree showing visibility flags ([V-off], [R-off], [EXCL]) and GN instance counts."""
    params = params or {}
    flt = (params.get("filter") or "").lower()
    type_filter = (params.get("type") or "").upper()
    md = params.get("max_depth")
    max_depth = int(md) if md is not None else None
    try:
        summarize = int(params.get("summarize", 25))
    except (TypeError, ValueError):
        summarize = 25
    filtering = bool(flt or type_filter)

    dg = bpy.context.evaluated_depsgraph_get()
    inst_counts = evaluated_instance_counts(dg)
    vl = bpy.context.view_layer

    def obj_flags(obj):
        flags = []
        v_hidden = bool(obj.hide_viewport)
        if not v_hidden:
            try:
                v_hidden = bool(obj.hide_get())
            except RuntimeError:
                v_hidden = True
        if v_hidden:
            flags.append("V-off")
        if obj.hide_render:
            flags.append("R-off")
        return f" [{' '.join(flags)}]" if flags else ""

    def obj_mods(obj):
        if obj.type != 'MESH' or not obj.modifiers:
            return ""
        parts = []
        for m in obj.modifiers:
            tag = m.type
            if not m.show_viewport:
                tag += "(off)"
            parts.append(tag)
        s = " {" + ", ".join(parts) + "}"
        ic = inst_counts.get(obj.name, 0)
        if ic:
            s += f" ({ic:,} GN inst)"
        return s

    def matches(obj, col_match=False):
        if type_filter and obj.type != type_filter:
            return False
        if flt and not col_match and flt not in obj.name.lower():
            return False
        return True

    def obj_line(obj, pad=""):
        active = " ● active" if obj == bpy.context.active_object else ""
        sel = " ◆" if obj.select_get() else ""
        lib = linked_status(obj)
        lib_tag = f" [{lib}]" if lib else ""
        inst_tag = f" [INST→{obj.instance_collection.name}]" if is_collection_instance(obj) else ""
        return f"{pad}├── {obj.name} [{obj.type}]{inst_tag}{obj_flags(obj)}{obj_mods(obj)}{lib_tag}{active}{sel}"

    shown = [0]
    hidden = [0]

    def emit_objects(objs, pad, lines, col_match=False):
        if not filtering and summarize and len(objs) > summarize:
            counts = Counter(o.type for o in objs)
            summary = ", ".join(f"{n} {t}" for t, n in counts.most_common())
            lines.append(f"{pad}├── … {len(objs)} objects ({summary})")
            hidden[0] += len(objs)
        else:
            for obj in objs:
                if matches(obj, col_match):
                    lines.append(obj_line(obj, pad))
                    shown[0] += 1

    def fmt_collection(col, depth=0, inherited_match=False):
        pad = "│   " * depth
        col_match = inherited_match or (bool(flt) and flt in col.name.lower())
        body = []
        emit_objects(list(col.objects), pad + "│   ", body, col_match)
        children = []
        if max_depth is None or depth < max_depth:
            for child in col.children:
                children += fmt_collection(child, depth + 1, col_match)
        elif col.children:
            children.append(f"{pad}│   ├── … {len(col.children)} sub-collection(s)")
        if filtering and not col_match and not body and not children:
            return []
        lc = find_layer_collection(vl.layer_collection, col.name)
        c_flags = []
        if lc is not None and lc.exclude:
            c_flags.append("EXCL")
        if col.hide_viewport:
            c_flags.append("V-off")
        if col.hide_render:
            c_flags.append("R-off")
        ftag = f" [{' '.join(c_flags)}]" if c_flags else ""
        return [f"{pad}├── {col.name}/{ftag}"] + body + children

    lines = ["Scene Collection"]
    for col in bpy.context.scene.collection.children:
        lines += fmt_collection(col)
    emit_objects(list(bpy.context.scene.collection.objects), "", lines)

    result = {"success": True, "tree": "\n".join(lines), "shown": shown[0]}
    if hidden[0]:
        result["summarized"] = hidden[0]
    if inst_counts:
        result["gn_instances"] = inst_counts
    return result


def _viewport_shading():
    wm = bpy.context.window_manager
    for win in (wm.windows if wm else []):
        screen = getattr(win, "screen", None)
        if not screen:
            continue
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                space = next((s for s in area.spaces if s.type == 'VIEW_3D'), None)
                if space:
                    return space.shading.type
    return None


def get_blender_status(params=None):
    bpy.context.view_layer.update()
    active = bpy.context.active_object
    focus_name = (params or {}).get("focus")
    focus_obj = bpy.data.objects.get(focus_name) if focus_name else None
    obj = focus_obj or active

    scene = bpy.context.scene
    vs = scene.view_settings
    status = {
        "mode": obj.mode if obj else "OBJECT",
        "active_object": obj.name if obj else None,
        "active_type": obj.type if obj else None,
        "selected_objects": [o.name for o in bpy.context.selected_objects],
        "object_count": len(scene.objects),
        "mesh_count": sum(1 for o in scene.objects if o.type == 'MESH'),
        "last_action": (
            {
                "id": state._history[-1]["id"],
                "label": state._history[-1]["label"],
                "tool": state._history[-1]["tool"],
            }
            if state._history else None
        ),
        "history_depth": len(state._history),
        "world_locked": bool(state._world_locked),
        "render": {
            "engine": scene.render.engine,
            "view_transform": vs.view_transform,
            "look": vs.look,
            "exposure": round(vs.exposure, 4),
            "gamma": round(vs.gamma, 4),
        },
    }
    vp = _viewport_shading()
    if vp is not None:
        status["viewport"] = vp

    if obj is not None:
        status["location"] = [round(float(v), 4) for v in obj.location]
        status["rotation_deg"] = [round(math.degrees(float(v)), 2) for v in obj.rotation_euler]
        if obj.type == 'MESH':
            mods = modifier_stack(obj)
            live = [m for m in mods if m.get("show_viewport")]
            if live:
                bb = eval_world_bbox(obj)
                status["dims_basis"] = "evaluated"
            else:
                bb = world_bbox(obj)
                status["dims_basis"] = "cage"
            if mods:
                status["modifiers"] = mods
        else:
            if is_collection_instance(obj):
                status["instance_collection"] = obj.instance_collection.name
            bb = world_bbox(obj)
        xmin, ymin, zmin, xmax, ymax, zmax = bb
        status["dimensions"] = [round(xmax - xmin, 4), round(ymax - ymin, 4), round(zmax - zmin, 4)]
        status["world_bounds"] = {
            "x": [round(xmin, 4), round(xmax, 4)],
            "y": [round(ymin, 4), round(ymax, 4)],
            "z": [round(zmin, 4), round(zmax, 4)],
        }

    dof = inspect_render.dof_status(scene)
    if dof:
        status["dof"] = dof
    return {"success": True, "status": status}


def ping(params=None):
    wm = bpy.context.window_manager
    label = (getattr(wm, "bb_label", "") or "").strip()
    path = bpy.data.filepath or ""
    meshes = sum(1 for o in bpy.context.scene.objects if o.type == 'MESH')
    return {
        "success": True,
        "ok_ping": True,
        "version": "2.0.0",
        "pid": os.getpid(),
        "port": state.PORT,
        "label": label,
        "blend_file": os.path.basename(path) if path else "",
        "blend_path": path,
        "mode": bpy.context.mode,
        "mesh_count": meshes,
        "blender_version": ".".join(str(v) for v in bpy.app.version),
    }


def new_scene(params=None):
    params = params or {}
    empty = bool(params.get("empty", False))
    bpy.ops.wm.read_homefile(app_template="")
    removed = []
    if empty:
        for obj in list(bpy.data.objects):
            removed.append(obj.name)
            bpy.data.objects.remove(obj, do_unlink=True)
    state.reset_history_state()
    if state._running:
        from . import server
        if not bpy.app.timers.is_registered(server.process_queue):
            bpy.app.timers.register(server.process_queue, persistent=True)
    return {
        "success": True,
        "reset_to": "empty scene" if empty else "default startup scene",
        "objects": state.scene_object_names(),
        "removed": removed,
    }


def delete_objects(params):
    targets = params.get("targets") or params.get("name")
    names = split_target_names(targets)
    if not names:
        return {"error": "delete requires `targets` (object/collection name or comma-list)"}
    deleted_objs = []
    deleted_cols = []
    missing = []
    for n in names:
        obj = bpy.data.objects.get(n)
        coll = bpy.data.collections.get(n)
        if obj is not None:
            deleted_objs.append(obj.name)
            bpy.data.objects.remove(obj, do_unlink=True)
        elif coll is not None:
            for member in list(coll.all_objects):
                deleted_objs.append(member.name)
                bpy.data.objects.remove(member, do_unlink=True)
            deleted_cols.append(coll.name)
            bpy.data.collections.remove(coll)
        else:
            missing.append(n)
    if not deleted_objs and not deleted_cols:
        return {"error": f"None of {missing} found"}
    return {
        "success": True,
        "deleted_objects": sorted(set(deleted_objs)),
        "deleted_collections": deleted_cols,
        "missing": missing,
    }


def set_visibility(params):
    """GN-safe visibility toggle!

    For collections: toggles ViewLayer LayerCollection.exclude (keeps GN Collection Info live!).
    For objects: toggles obj.hide_set() (eye icon, keeps GN Collection Info live!) unless
    disable_viewport=True is explicitly requested.
    """
    target = params.get("target") or params.get("name")
    if not target:
        return {"error": "visibility requires `target` (object or collection name)"}
    viewport = params.get("viewport")
    render = params.get("render")
    disable_vp = bool(params.get("disable_viewport", False))
    if viewport is None and render is None:
        return {"error": "pass viewport=<bool> and/or render=<bool>"}

    names = split_target_names(target)
    changed = []
    errors = []
    for n in names:
        coll = bpy.data.collections.get(n)
        obj = bpy.data.objects.get(n)
        if coll is not None:
            entry = {"name": n, "kind": "collection"}
            if viewport is not None:
                ok, err = set_collection_excluded(n, exclude=not bool(viewport))
                if not ok:
                    errors.append(err)
                    continue
                entry["excluded"] = not bool(viewport)
            if render is not None:
                coll.hide_render = not bool(render)
                entry["hide_render"] = not bool(render)
            changed.append(entry)
        elif obj is not None:
            entry = {"name": n, "kind": "object"}
            if viewport is not None:
                if disable_vp:
                    obj.hide_viewport = not bool(viewport)
                    entry["hide_viewport"] = not bool(viewport)
                else:
                    try:
                        obj.hide_set(not bool(viewport))
                        entry["hide_eye"] = not bool(viewport)
                    except RuntimeError:
                        obj.hide_viewport = not bool(viewport)
                        entry["hide_viewport"] = not bool(viewport)
            if render is not None:
                obj.hide_render = not bool(render)
                entry["hide_render"] = not bool(render)
            changed.append(entry)
        else:
            errors.append(f"'{n}' not found")
    if not changed:
        return {"error": "; ".join(errors) or "nothing changed"}
    bpy.context.view_layer.update()
    return {"success": True, "changed": changed, "errors": errors}


_SKIP_MOD_PROPS = {"name", "type", "execution_time", "is_override_data", "show_on_cage",
                   "show_in_editmode", "show_render", "show_viewport"}


def _trace_shader_socket(sock, depth=0, max_depth=4):
    """Build a concise upstream chain string for a linked shader input."""
    if sock is None or not sock.is_linked:
        return None
    if depth >= max_depth:
        return "…"
    src_node = sock.links[0].from_node
    label = src_node.bl_idname.replace("ShaderNode", "")
    # Include a couple of informative scalar settings when present
    hints = []
    for k in ("Scale", "Detail", "Strength", "Roughness", "Fac"):
        inp = src_node.inputs.get(k) if hasattr(src_node, "inputs") else None
        if inp is not None and not inp.is_linked and hasattr(inp, "default_value"):
            val = inp.default_value
            if isinstance(val, (int, float)):
                hints.append(f"{k}={round(float(val), 2)}")
    if src_node.type == 'TEX_IMAGE' and getattr(src_node, "image", None) is not None:
        hints.append(src_node.image.name)
    if hints:
        label += f"({', '.join(hints[:2])})"

    # Trace primary upstream input
    upstream = None
    for cand in ("Color", "Fac", "Height", "Vector", "Image", "A"):
        inp = src_node.inputs.get(cand) if hasattr(src_node, "inputs") else None
        if inp is not None and inp.is_linked:
            upstream = _trace_shader_socket(inp, depth + 1, max_depth)
            break
    if upstream is None:
        for inp in getattr(src_node, "inputs", ()):
            if inp.is_linked:
                upstream = _trace_shader_socket(inp, depth + 1, max_depth)
                break
    return f"{label} <- {upstream}" if upstream else label


def inspect_material_data(mat):
    """Structured shader summary for a Material datablock (Blender 5.3 deprecation-free)."""
    if mat is None:
        return {"name": None, "surface_linked": False, "node_count": 0, "bsdf": {}}
    nt = getattr(mat, "node_tree", None)
    if nt is None:
        return {"name": mat.name, "surface_linked": False, "node_count": 0, "bsdf": {}}

    outs = [n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL']
    surface_linked = any(
        o.inputs["Surface"].is_linked for o in outs if "Surface" in o.inputs
    )
    bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    bsdf_info = {}
    if bsdf is not None:
        for label in ("Base Color", "Roughness", "Metallic", "Coat Weight",
                      "Subsurface Weight", "Emission Strength", "Alpha", "Normal"):
            inp = bsdf.inputs.get(label)
            if inp is None:
                continue
            key = label.lower().replace(" ", "_")
            if inp.is_linked:
                bsdf_info[key] = _trace_shader_socket(inp)
            elif label == "Normal":
                continue
            elif hasattr(inp, "default_value"):
                val = inp.default_value
                if isinstance(val, (int, float)):
                    fv = round(float(val), 4)
                    # Skip zero default clutter for optional channels
                    if key in ("coat_weight", "subsurface_weight", "emission_strength") and fv == 0.0:
                        continue
                    if key == "alpha" and fv == 1.0:
                        continue
                    bsdf_info[key] = fv
                else:
                    try:
                        bsdf_info[key] = [round(float(x), 3) for x in tuple(val)[:4]]
                    except Exception:
                        bsdf_info[key] = str(val)
    return {
        "name": mat.name,
        "surface_linked": surface_linked,
        "node_count": len(nt.nodes),
        "bsdf": bsdf_info,
    }


def _gn_input_summary(mod):
    """Compact dict of Geometry Nodes modifier socket values (Blender 5.3-safe)."""
    ng = getattr(mod, "node_group", None)
    if ng is None or not hasattr(ng, "interface"):
        return {}
    out = {}
    for item in ng.interface.items_tree:
        if getattr(item, "item_type", None) != 'SOCKET':
            continue
        if getattr(item, "in_out", None) != 'INPUT':
            continue
        if getattr(item, "socket_type", "") == 'NodeSocketGeometry':
            continue
        ident = getattr(item, "identifier", None)
        if not ident:
            continue
        v = None
        # Blender 5.3 removed IDProperty membership checks (`in mod`) on some NodesModifiers;
        # guard both subscript access and fallback to mod.properties when present.
        try:
            v = mod[ident]
        except (KeyError, TypeError, AttributeError):
            props = getattr(mod, "properties", None)
            if props is not None and hasattr(props, "inputs") and ident in props.inputs:
                v = getattr(props.inputs[ident], "value", None)
            else:
                continue
        if v is None:
            continue
        try:
            if isinstance(v, bool):
                out[item.name] = v
            elif isinstance(v, (int, float)):
                out[item.name] = round(float(v), 4) if isinstance(v, float) else int(v)
            elif hasattr(v, "name"):
                out[item.name] = v.name
            elif hasattr(v, "__len__"):
                out[item.name] = [round(float(x), 3) if isinstance(x, float) else x for x in list(v)[:4]]
        except Exception:
            continue
        if len(out) >= 8:
            break
    return out


def inspect_object(params=None):
    """Deep inspection dossier for one object (modifiers+params, shaders, vgroups, shape keys, UVs)."""
    params = params or {}
    name = (params.get("target") or params.get("name") or "").strip()
    obj = bpy.data.objects.get(name) if name else bpy.context.active_object
    if obj is None:
        return {"error": f"Object '{name}' not found" if name else "No active object to inspect"}

    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    inst_counts = evaluated_instance_counts(dg)

    cage_bb = world_bbox(obj)
    eval_bb = eval_world_bbox(obj) if (obj.type == 'MESH' and any(m.show_viewport for m in obj.modifiers)) else cage_bb
    dims = [round(eval_bb[i + 3] - eval_bb[i], 4) for i in range(3)]
    sx, sy, sz = (float(obj.scale.x), float(obj.scale.y), float(obj.scale.z))

    v_hidden = bool(obj.hide_viewport)
    if not v_hidden:
        try:
            v_hidden = bool(obj.hide_get())
        except RuntimeError:
            v_hidden = True

    mods_out = []
    for m in getattr(obj, "modifiers", ()):
        raw_props = state._modifier_props(m)
        filtered = {
            k: v for k, v in raw_props.items()
            if k not in _SKIP_MOD_PROPS and v not in (None, "", False, 0.0, 0)
        }
        entry = {
            "name": m.name,
            "type": m.type,
            "show_viewport": bool(m.show_viewport),
            "show_render": bool(m.show_render),
            "params": dict(list(filtered.items())[:8]),
        }
        if m.type == 'NODES':
            entry["node_group"] = m.node_group.name if m.node_group else None
            entry["gn_inputs"] = _gn_input_summary(m)
            ic = inst_counts.get(obj.name, 0)
            if ic:
                entry["gn_instances"] = ic
        mods_out.append(entry)

    mats_out = []
    if obj.data is not None and hasattr(obj.data, "materials"):
        for idx, mat in enumerate(obj.data.materials):
            info = inspect_material_data(mat)
            info["slot"] = idx
            mats_out.append(info)
    inst_mesh_count = 0
    inst_unique_tris = 0
    if is_collection_instance(obj):
        seen_me = set()
        seen_mats = set()
        for mo, _m in iter_world_meshes(obj):
            inst_mesh_count += 1
            if mo.data not in seen_me:
                seen_me.add(mo.data)
                inst_unique_tris += sum(max(0, len(p.vertices) - 2) for p in mo.data.polygons)
            if len(mats_out) < 12 and hasattr(mo.data, "materials"):
                for mat in mo.data.materials:
                    if mat is not None and mat.name not in seen_mats:
                        seen_mats.add(mat.name)
                        info = inspect_material_data(mat)
                        info["slot"] = len(mats_out)
                        mats_out.append(info)
                        if len(mats_out) >= 12:
                            break

    vgroups_out = []
    uvs_out = []
    shape_keys_out = []
    if obj.type == 'MESH' and obj.data is not None:
        me = obj.data
        if obj.vertex_groups:
            if len(me.vertices) <= 50_000:
                per_vg = {vg.index: [] for vg in obj.vertex_groups}
                for v in me.vertices:
                    for g in v.groups:
                        if g.group in per_vg:
                            per_vg[g.group].append(float(g.weight))
                for vg in obj.vertex_groups:
                    ws = per_vg[vg.index]
                    if ws:
                        vgroups_out.append({
                            "name": vg.name,
                            "vert_count": len(ws),
                            "weight_range": [round(min(ws), 3), round(max(ws), 3)],
                        })
                    else:
                        vgroups_out.append({"name": vg.name, "vert_count": 0, "weight_range": None})
            else:
                vgroups_out = [{"name": vg.name} for vg in obj.vertex_groups]

        if me.uv_layers:
            uvs_out = [
                {
                    "name": uv.name,
                    "active": bool(uv.active),
                    "active_render": bool(uv.active_render),
                }
                for uv in me.uv_layers
            ]

        sk = getattr(me, "shape_keys", None)
        if sk is not None:
            for idx, kb in enumerate(sk.key_blocks):
                shape_keys_out.append({
                    "name": kb.name,
                    "value": round(float(kb.value), 4),
                    "active": (idx == obj.active_shape_key_index),
                })

    res = {
        "success": True,
        "name": obj.name,
        "type": obj.type,
        "parent": obj.parent.name if obj.parent else None,
        "collections": [c.name for c in obj.users_collection],
        "visibility": {
            "hide_viewport": bool(obj.hide_viewport),
            "hide_eye": v_hidden,
            "hide_render": bool(obj.hide_render),
        },
        "transform": {
            "location": [round(float(x), 4) for x in obj.location],
            "rotation_deg": [round(math.degrees(float(x)), 2) for x in obj.rotation_euler],
            "scale": [round(sx, 4), round(sy, 4), round(sz, 4)],
            "unapplied_scale": any(abs(s - 1.0) > 1e-3 for s in (sx, sy, sz)),
        },
        "eval_dims": dims,
        "eval_bounds": {
            "x": [round(eval_bb[0], 4), round(eval_bb[3], 4)],
            "y": [round(eval_bb[1], 4), round(eval_bb[4], 4)],
            "z": [round(eval_bb[2], 4), round(eval_bb[5], 4)],
        },
        "modifiers": mods_out,
        "materials": mats_out,
        "vertex_groups": vgroups_out,
        "uv_layers": uvs_out,
        "shape_keys": shape_keys_out,
    }
    if is_collection_instance(obj):
        res["instance_collection"] = obj.instance_collection.name
        res["instanced_mesh_count"] = inst_mesh_count
        res["instanced_unique_tris"] = inst_unique_tris
    return res


# ── Live Selection Inspection, 9-Point Wall Snap & Texture/VRAM Ops ──────────

_CARDINAL_DIRS = {
    "+X": mathutils.Vector((1.0, 0.0, 0.0)),
    "-X": mathutils.Vector((-1.0, 0.0, 0.0)),
    "+Y": mathutils.Vector((0.0, 1.0, 0.0)),
    "-Y": mathutils.Vector((0.0, -1.0, 0.0)),
    "+Z": mathutils.Vector((0.0, 0.0, 1.0)),
    "-Z": mathutils.Vector((0.0, 0.0, -1.0)),
}


def _face_ray_origins(bb, direction_vec, grid=1, inset=0.08, push=0.002):
    """Build grid×grid ray origins starting `push` m outside the trailing bbox face."""
    x0, y0, z0, x1, y1, z1 = bb
    cx, cy, cz = 0.5 * (x0 + x1), 0.5 * (y0 + y1), 0.5 * (z0 + z1)

    def _samples(lo, hi, mid):
        if grid <= 1 or (hi - lo) <= 1e-4:
            return [mid]
        span = (hi - lo) * (0.5 - inset)
        if grid == 2:
            return [mid - span, mid + span]
        return [mid - span + (2.0 * span * i / (grid - 1)) for i in range(grid)]

    pts = []
    if abs(direction_vec.x) > 0.5:
        ox = x1 + push if direction_vec.x > 0 else x0 - push
        for sy in _samples(y0, y1, cy):
            for sz in _samples(z0, z1, cz):
                pts.append(mathutils.Vector((ox, sy, sz)))
    elif abs(direction_vec.y) > 0.5:
        oy = y1 + push if direction_vec.y > 0 else y0 - push
        for sx in _samples(x0, x1, cx):
            for sz in _samples(z0, z1, cz):
                pts.append(mathutils.Vector((sx, oy, sz)))
    else:
        oz = z1 + push if direction_vec.z > 0 else z0 - push
        for sx in _samples(x0, x1, cx):
            for sy in _samples(y0, y1, cy):
                pts.append(mathutils.Vector((sx, sy, oz)))
    return pts


def _cast_min_hit(deps, origins, direction_vec, max_dist=5.0):
    scene = bpy.context.scene
    best = None
    for pt in origins:
        hit, loc, norm, _idx, hobj, _mat = scene.ray_cast(deps, pt, direction_vec, distance=max_dist)
        if hit:
            d = (loc - pt).length
            if best is None or d < best[0]:
                best = (d, loc, norm, hobj)
    return best


def get_selection(params=None):
    """Read live viewport selection with exact instance-aware dims and 6-way cardinal surface gaps."""
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    active = bpy.context.active_object
    sel = list(bpy.context.selected_objects)
    if not sel and active is not None:
        sel = [active]
    max_dist = float((params or {}).get("max_dist", 5.0))

    items = []
    for obj in sel[:20]:
        bb = world_bbox(obj)
        dims = [round(bb[i + 3] - bb[i], 4) for i in range(3)]
        nearby = {}
        push = 0.002
        for dname, dvec in _CARDINAL_DIRS.items():
            orig = _face_ray_origins(bb, dvec, grid=1, push=push)
            hit = _cast_min_hit(deps, orig, dvec, max_dist=max_dist)
            if hit is not None:
                dist, loc, _norm, hobj = hit
                gap = dist + push
                nearby[dname] = {
                    "hit": hobj.name if hobj else None,
                    "gap_mm": round(gap * 1000.0, 1),
                    "hit_point": [round(float(v), 4) for v in loc],
                }
        entry = {
            "name": obj.name,
            "type": obj.type,
            "mode": obj.mode,
            "active": (obj == active),
            "collections": [c.name for c in obj.users_collection],
            "location": [round(float(v), 4) for v in obj.location],
            "rotation_deg": [round(math.degrees(float(v)), 2) for v in obj.rotation_euler],
            "scale": [round(float(v), 4) for v in obj.scale],
            "dims": dims,
            "world_bounds": {
                "x": [round(bb[0], 4), round(bb[3], 4)],
                "y": [round(bb[1], 4), round(bb[4], 4)],
                "z": [round(bb[2], 4), round(bb[5], 4)],
            },
            "nearby_surfaces": nearby,
        }
        if obj.type == 'MESH' and obj.data is not None:
            sel_v, sel_e, sel_f = [], [], []
            if obj.mode == 'EDIT':
                try:
                    import bmesh as _bm
                    bm_ed = _bm.from_edit_mesh(obj.data)
                    bm_ed.verts.ensure_lookup_table()
                    bm_ed.edges.ensure_lookup_table()
                    bm_ed.faces.ensure_lookup_table()
                    sel_v = [v.index for v in bm_ed.verts if v.select]
                    sel_e = [e.index for e in bm_ed.edges if e.select]
                    sel_f = [f.index for f in bm_ed.faces if f.select]
                except Exception:
                    pass
            else:
                sel_v = [v.index for v in obj.data.vertices if v.select]
                sel_e = [e.index for e in obj.data.edges if e.select]
                sel_f = [p.index for p in obj.data.polygons if p.select]
            if sel_v or sel_e or sel_f:
                entry["mesh_selection"] = {
                    "verts_count": len(sel_v),
                    "edges_count": len(sel_e),
                    "faces_count": len(sel_f),
                    "verts": sel_v[:200],
                    "edges": sel_e[:200],
                    "faces": sel_f[:200],
                }
        if is_collection_instance(obj):
            entry["instance_collection"] = obj.instance_collection.name
        items.append(entry)

    return {
        "success": True,
        "active": active.name if active else None,
        "count": len(sel),
        "selected": items,
    }


def snap_flush(params=None):
    """Multi-point raycast flush snap (works on MESH and Collection Instances; avoids proud trim clipping)."""
    params = params or {}
    targets = params.get("targets")
    if targets:
        names = split_target_names(targets)
        objs = []
        for n in names:
            o = bpy.data.objects.get(n)
            if o is None:
                return {"error": f"Object '{n}' not found"}
            objs.append(o)
    else:
        objs = list(bpy.context.selected_objects)
        if not objs and bpy.context.active_object is not None:
            objs = [bpy.context.active_object]
    if not objs:
        return {"error": "No targets specified and nothing selected in viewport"}

    direction = (params.get("direction") or "auto").upper().strip()
    if direction != "AUTO" and direction not in _CARDINAL_DIRS:
        return {"error": f"direction must be one of AUTO, {', '.join(_CARDINAL_DIRS)}"}
    offset = float(params.get("offset", 0.002 if direction != "-Z" else 0.0))
    grid = max(1, min(5, int(params.get("grid", 3))))
    max_dist = float(params.get("max_dist", 5.0))
    push = 0.002

    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    snapped = []
    errors = []

    for obj in objs:
        bb = world_bbox(obj)
        chosen_dir = direction
        chosen_hit = None
        if direction == "AUTO":
            best_auto = None
            for dname in ("+X", "-X", "+Y", "-Y"):
                dvec = _CARDINAL_DIRS[dname]
                orig = _face_ray_origins(bb, dvec, grid=grid, push=push)
                hit = _cast_min_hit(deps, orig, dvec, max_dist=min(max_dist, 1.5))
                if hit is not None and (best_auto is None or hit[0] < best_auto[0]):
                    best_auto = (hit[0], dname, hit)
            if best_auto is None:
                errors.append(f"'{obj.name}': no wall surface found within 1.5m on ±X/±Y")
                continue
            chosen_dir = best_auto[1]
            chosen_hit = best_auto[2]
        else:
            dvec = _CARDINAL_DIRS[chosen_dir]
            orig = _face_ray_origins(bb, dvec, grid=grid, push=push)
            chosen_hit = _cast_min_hit(deps, orig, dvec, max_dist=max_dist)
            if chosen_hit is None:
                errors.append(f"'{obj.name}': no surface hit along {chosen_dir} within {max_dist}m")
                continue

        dvec = _CARDINAL_DIRS[chosen_dir]
        dist, hit_loc, _norm, hobj = chosen_hit
        before_loc = [round(float(v), 4) for v in obj.location]
        shift_amt = max(0.0, (dist + push) - offset)
        obj.location = obj.location + dvec * shift_amt
        bpy.context.view_layer.update()
        deps = bpy.context.evaluated_depsgraph_get()

        bb2 = world_bbox(obj)
        verify_orig = _face_ray_origins(bb2, dvec, grid=grid, push=0.0005)
        vhit = _cast_min_hit(deps, verify_orig, dvec, max_dist=max_dist)
        vgap_mm = round((vhit[0] + 0.0005) * 1000.0, 2) if vhit is not None else None
        snapped.append({
            "object": obj.name,
            "direction": chosen_dir,
            "before": before_loc,
            "after": [round(float(v), 4) for v in obj.location],
            "shift_mm": round(shift_amt * 1000.0, 1),
            "hit_object": hobj.name if hobj else None,
            "hit_point": [round(float(v), 4) for v in hit_loc],
            "verified_gap_mm": vgap_mm,
        })

    if not snapped:
        return {"error": "; ".join(errors) or "nothing snapped"}
    return {"success": True, "snapped": snapped, "errors": errors}


def _image_dup_groups():
    groups = collections.defaultdict(list)
    total_rgba_bytes = 0
    sizes = []
    for img in bpy.data.images:
        w, h = int(img.size[0]), int(img.size[1])
        rgba_b = w * h * 4
        total_rgba_bytes += rgba_b
        if rgba_b > 0:
            sizes.append((rgba_b, w, h, img.name))
        if img.source != 'FILE' or not img.filepath:
            continue
        fp = bpy.path.abspath(img.filepath)
        if os.path.isfile(fp):
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            groups[(os.path.basename(fp), sz)].append(img)
    sizes.sort(reverse=True)
    return groups, total_rgba_bytes, sizes


def vram_audit(params=None):
    """Estimate image VRAM usage, duplicate file-backed textures, unique tris, and Cycles texture limit."""
    groups, total_rgba_bytes, sizes = _image_dup_groups()
    dup_count = 0
    dup_disk_bytes = 0
    for (_bn, sz), imgs in groups.items():
        if len(imgs) > 1:
            n_dup = len(imgs) - 1
            dup_count += n_dup
            dup_disk_bytes += sz * n_dup

    seen_me = set()
    unique_tris = 0
    for o in bpy.data.objects:
        if o.type == 'MESH' and o.data is not None and o.data not in seen_me:
            seen_me.add(o.data)
            unique_tris += sum(max(0, len(p.vertices) - 2) for p in o.data.polygons)

    sc = bpy.context.scene
    tex_limit = getattr(sc.cycles, "texture_limit_render", None) if hasattr(sc, "cycles") else None
    est_gb = round(total_rgba_bytes / 1e9, 2)
    warnings = []
    if dup_count > 0:
        warnings.append(f"{dup_count} duplicate image datablock(s) ({dup_disk_bytes / 1e6:.1f} MB on disk) — run `scene op=dedup_images`")
    if est_gb > 12.0 and str(tex_limit) in ("OFF", "None", ""):
        warnings.append(f"raw RGBA textures ~{est_gb} GB with texture_limit_render={tex_limit} — pass texture_limit=2048 to avoid GPU OOM")

    return {
        "success": True,
        "image_count": len(bpy.data.images),
        "duplicate_images": dup_count,
        "duplicate_disk_mb": round(dup_disk_bytes / 1e6, 1),
        "est_raw_vram_gb": est_gb,
        "top_largest": [
            {"name": nm, "res": f"{w}x{h}", "rgba_mb": round(b / 1e6, 1)}
            for b, w, h, nm in sizes[:8]
        ],
        "unique_tris": unique_tris,
        "use_simplify": bool(sc.render.use_simplify),
        "texture_limit_render": str(tex_limit) if tex_limit is not None else None,
        "warning": "; ".join(warnings) if warnings else None,
    }


def dedup_images(params=None):
    """Deduplicate identical file-backed bpy.data.images and remap all material/node-group references."""
    before = len(bpy.data.images)
    groups, _rgba_before, _sizes = _image_dup_groups()
    remap = {}
    saved_disk_bytes = 0
    for (_bn, sz), imgs in groups.items():
        if len(imgs) > 1:
            canon = imgs[0]
            for dup in imgs[1:]:
                remap[dup] = canon
                saved_disk_bytes += sz

    remapped_nodes = 0
    for db in list(bpy.data.materials) + list(bpy.data.node_groups):
        nt = db.node_tree if isinstance(db, bpy.types.Material) else db
        if nt is None or not hasattr(nt, "nodes"):
            continue
        for n in nt.nodes:
            if n.type == 'TEX_IMAGE' and n.image in remap:
                n.image = remap[n.image]
                remapped_nodes += 1

    removed = 0
    for dup in remap:
        if dup.users == 0:
            bpy.data.images.remove(dup)
            removed += 1

    _g2, rgba_after, _s2 = _image_dup_groups()
    return {
        "success": True,
        "before": before,
        "after": len(bpy.data.images),
        "removed": removed,
        "remapped_nodes": remapped_nodes,
        "saved_disk_mb": round(saved_disk_bytes / 1e6, 1),
        "est_raw_vram_gb": round(rgba_after / 1e9, 2),
    }


TOOLS = {
    "get_scene_tree": get_scene_tree,
    "get_blender_status": get_blender_status,
    "get_selection": get_selection,
    "snap_flush": snap_flush,
    "vram_audit": vram_audit,
    "dedup_images": dedup_images,
    "inspect_object": inspect_object,
    "ping": ping,
    "new_scene": new_scene,
    "delete_objects": delete_objects,
    "set_visibility": set_visibility,
}
