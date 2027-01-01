"""Save/open/list .blend files, import/export meshes (incl. USD), and prototype-isolated asset instancing (Blender 5.3)."""

import math
import os

import bpy
import mathutils

from .common import (
    is_hidden_proto_collection,
    resolve_targets,
    set_collection_excluded,
    world_bbox,
)

DESIGNS_DIR = os.path.expanduser("~/blender-designs")
PROTO_ROOT_NAME = "_BB_Prototypes"


def _designs_dir():
    os.makedirs(DESIGNS_DIR, exist_ok=True)
    return DESIGNS_DIR


def _resolve_blend_path(name):
    p = os.path.expanduser(name.strip())
    if os.path.isabs(p) or os.sep in p:
        return p if p.endswith(".blend") else p + ".blend"
    return os.path.join(_designs_dir(), p if p.endswith(".blend") else p + ".blend")


def save_design(params):
    name = (params.get("name") or params.get("path") or "").strip()
    if not name:
        return {"error": "save requires `name` (or absolute `path`)"}
    path = _resolve_blend_path(name)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    do_pack = bool(params.get("pack", True))
    packed = False
    if do_pack:
        try:
            bpy.ops.file.pack_all()
            packed = True
        except Exception:
            pass
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
    return {"success": True, "saved": path, "packed": packed}


def open_design(params):
    name = (params.get("name") or params.get("path") or "").strip()
    if not name:
        return {"error": "open requires `name` (or absolute `path`)"}
    path = _resolve_blend_path(name)
    if not os.path.isfile(path):
        return {"error": f"no design at {path}"}
    load_ui = bool(params.get("load_ui", False))
    bpy.ops.wm.open_mainfile(filepath=path, load_ui=load_ui)
    from . import server, state
    state.reset_history_state()
    if state._running and not bpy.app.timers.is_registered(server.process_queue):
        bpy.app.timers.register(server.process_queue, persistent=True)
    return {"success": True, "opened": path, "load_ui": load_ui}


def list_designs(params=None):
    d = _designs_dir()
    files = sorted(f for f in os.listdir(d) if f.endswith(".blend"))
    return {"success": True, "dir": d, "designs": files}


def _imp_stl(p):
    try:
        bpy.ops.wm.stl_import(filepath=p)
    except AttributeError:
        bpy.ops.import_mesh.stl(filepath=p)


def _imp_ply(p):
    try:
        bpy.ops.wm.ply_import(filepath=p)
    except AttributeError:
        bpy.ops.import_mesh.ply(filepath=p)


def _imp_fbx(p):
    try:
        bpy.ops.wm.fbx_import(filepath=p)
    except AttributeError:
        bpy.ops.import_scene.fbx(filepath=p)


def _imp_usd(p):
    bpy.ops.wm.usd_import(
        filepath=p,
        import_materials=True,
        import_usd_preview=True,
        support_scene_instancing=True,
        scale=1.0,
    )


_IMPORTERS = {
    ".obj": lambda p: bpy.ops.wm.obj_import(filepath=p),
    ".stl": _imp_stl,
    ".ply": _imp_ply,
    ".glb": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".gltf": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".fbx": _imp_fbx,
    ".usd": _imp_usd,
    ".usda": _imp_usd,
    ".usdc": _imp_usd,
}


def _append_blend(path, name_filter, link):
    with bpy.data.libraries.load(path, link=link) as (data_from, data_to):
        names = list(data_from.objects)
        if name_filter:
            nf = name_filter.lower()
            names = [n for n in names if nf in n.lower()]
        if not names:
            return {"error": f"no objects in '{path}' matching '{name_filter}'"}
        data_to.objects = names
    appended = [ob for ob in data_to.objects if ob is not None]
    coll = bpy.context.scene.collection
    for ob in appended:
        try:
            coll.objects.link(ob)
        except RuntimeError:
            pass
    meshes = [
        {"name": ob.name, "verts": len(ob.data.vertices), "faces": len(ob.data.polygons)}
        for ob in appended if ob.type == 'MESH'
    ]
    return {
        "success": True,
        "imported": [ob.name for ob in appended],
        "meshes": meshes,
        "path": path,
        "mode": "link" if link else "append",
    }


def import_mesh(params):
    path = os.path.expanduser((params.get("path") or "").strip())
    if not path:
        return {"error": "import requires `path`"}
    if not os.path.isfile(path):
        return {"error": f"no file at {path}"}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        try:
            return _append_blend(path, (params.get("name") or "").strip(), bool(params.get("link", False)))
        except Exception as e:
            return {"error": f"append failed: {e}"}
    imp = _IMPORTERS.get(ext)
    if imp is None:
        return {"error": f"unsupported format '{ext}'; supported: {', '.join(sorted(_IMPORTERS))}, .blend"}
    before = set(bpy.data.objects.keys())
    try:
        imp(path)
    except Exception as e:
        return {"error": f"import failed: {e}"}
    new = sorted(set(bpy.data.objects.keys()) - before)
    meshes = [
        {"name": n, "verts": len(bpy.data.objects[n].data.vertices), "faces": len(bpy.data.objects[n].data.polygons)}
        for n in new if bpy.data.objects[n].type == 'MESH'
    ]
    return {"success": True, "imported": new, "meshes": meshes, "path": path}


def _ensure_collection(name, parent=None):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        target = parent if parent is not None else bpy.context.scene.collection
        target.children.link(col)
    return col


def _proto_collection_bbox(col):
    xs, ys, zs = [], [], []

    def _walk(c):
        for o in c.objects:
            if o.parent is None:
                yield o
        for sc in c.children:
            if not is_hidden_proto_collection(sc):
                yield from _walk(sc)

    for root_obj in _walk(col):
        bb = world_bbox(root_obj)
        if bb is None:
            continue
        xs.extend((bb[0], bb[3]))
        ys.extend((bb[1], bb[4]))
        zs.extend((bb[2], bb[5]))
    if not xs:
        return None
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def _proto_mesh_stats(col):
    mesh_count = 0
    tri_count = 0
    seen = set()

    def _walk(c):
        nonlocal mesh_count, tri_count
        for o in c.objects:
            if o.type == 'MESH' and o.data is not None:
                mesh_count += 1
                if o.data not in seen:
                    seen.add(o.data)
                    tri_count += sum(max(0, len(p.vertices) - 2) for p in o.data.polygons)
        for sc in c.children:
            _walk(sc)

    _walk(col)
    return mesh_count, tri_count


def _parse_vec3(val, default=(0.0, 0.0, 0.0)):
    if val is None or val == "":
        return tuple(float(x) for x in default)
    if isinstance(val, (int, float)):
        f = float(val)
        return (f, f, f)
    if isinstance(val, str):
        parts = [p.strip() for p in val.split(",") if p.strip()]
        if len(parts) == 1:
            f = float(parts[0])
            return (f, f, f)
        if len(parts) == 3:
            return tuple(float(p) for p in parts)
        raise ValueError(f"Expected 3 numbers, got {val!r}")
    if len(val) == 3:
        return tuple(float(x) for x in val)
    raise ValueError(f"Expected vec3, got {val!r}")


def place_instance_impl(proto_name, name="", collection="", loc=(0.0, 0.0, 0.0),
                        rot_deg=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0)):
    """Place a Collection Instance Empty referencing an existing prototype collection."""
    pcol = bpy.data.collections.get(proto_name)
    if pcol is None and not proto_name.startswith("Proto_"):
        pcol = bpy.data.collections.get(f"Proto_{proto_name}")
    if pcol is None:
        return None, f"Prototype collection '{proto_name}' not found"
    target_col = _ensure_collection(collection) if collection else bpy.context.scene.collection
    inst_name = (name or pcol.name.replace("Proto_", "")).strip()
    emp = bpy.data.objects.new(inst_name, None)
    emp.instance_type = 'COLLECTION'
    emp.instance_collection = pcol
    emp.empty_display_type = 'PLAIN_AXES'
    emp.empty_display_size = 0.15
    emp.location = mathutils.Vector(_parse_vec3(loc, (0.0, 0.0, 0.0)))
    r = _parse_vec3(rot_deg, (0.0, 0.0, 0.0))
    emp.rotation_euler = (math.radians(r[0]), math.radians(r[1]), math.radians(r[2]))
    emp.scale = mathutils.Vector(_parse_vec3(scale, (1.0, 1.0, 1.0)))
    target_col.objects.link(emp)
    bpy.context.view_layer.update()
    return emp, None


def import_asset(params):
    """Import an external asset (.usd/.usda/.usdc/.glb/.gltf/.fbx/.obj/.stl) into an
    isolated, bottom-center-normalized prototype collection under `_BB_Prototypes`,
    and optionally place a Collection Instance in the scene."""
    path = os.path.abspath(os.path.expanduser((params.get("path") or "").strip()))
    if not path:
        return {"error": "import_asset requires `path`"}
    if not os.path.isfile(path):
        return {"error": f"no file at {path}"}
    ext = os.path.splitext(path)[1].lower()
    imp = _IMPORTERS.get(ext)
    if imp is None:
        return {"error": f"unsupported format '{ext}'; supported: {', '.join(sorted(_IMPORTERS))}"}

    asset_name = (params.get("asset_name") or params.get("name") or "").strip()
    if not asset_name:
        asset_name = os.path.splitext(os.path.basename(path))[0]
    proto_name = f"Proto_{asset_name}"
    reuse = bool(params.get("reuse", True))
    normalize = bool(params.get("normalize", True))
    do_place = bool(params.get("place", True))
    collection = (params.get("collection") or "").strip()
    inst_name = (params.get("instance_name") or asset_name).strip()

    proto_root = _ensure_collection(PROTO_ROOT_NAME)
    existing = bpy.data.collections.get(proto_name)
    reused = False

    if existing is not None and reuse:
        proto_col = existing
        reused = True
        raw_bb = _proto_collection_bbox(proto_col)
    else:
        if existing is not None:
            def _del_rec(c):
                for sc in list(c.children):
                    _del_rec(sc)
                for o in list(c.objects):
                    bpy.data.objects.remove(o, do_unlink=True)
                bpy.data.collections.remove(c)
            _del_rec(existing)

        scene_col = bpy.context.scene.collection
        before_cols = set(bpy.data.collections)
        before_scene_cols = set(scene_col.children)
        before_scene_objs = set(scene_col.objects)
        prev_active_lc = bpy.context.view_layer.active_layer_collection
        bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection
        try:
            imp(path)
        except Exception as e:
            return {"error": f"import_asset failed: {e}"}
        finally:
            try:
                bpy.context.view_layer.active_layer_collection = prev_active_lc
            except Exception:
                pass

        new_cols = [c for c in bpy.data.collections if c not in before_cols]
        new_scene_cols = [c for c in scene_col.children if c not in before_scene_cols]
        new_scene_objs = [o for o in scene_col.objects if o not in before_scene_objs]

        proto_col = bpy.data.collections.new(proto_name)
        proto_root.children.link(proto_col)

        for c in new_scene_cols:
            try:
                scene_col.children.unlink(c)
            except RuntimeError:
                pass
            if c.name == "prototypes" or c.name.startswith("prototypes."):
                c.name = f"usd_proto_{asset_name}"
                c.hide_viewport = True
                c.hide_render = True
            proto_col.children.link(c)

        for c in new_cols:
            if c.name == "prototypes" or c.name.startswith("prototypes."):
                c.name = f"usd_proto_{asset_name}"
                c.hide_viewport = True
                c.hide_render = True

        for o in new_scene_objs:
            try:
                scene_col.objects.unlink(o)
            except RuntimeError:
                pass
            proto_col.objects.link(o)

        bpy.context.view_layer.update()
        raw_bb = _proto_collection_bbox(proto_col)
        if raw_bb is None:
            return {"error": f"imported asset '{asset_name}' has empty geometry bounds"}

        if normalize:
            cx = 0.5 * (raw_bb[0] + raw_bb[3])
            cy = 0.5 * (raw_bb[1] + raw_bb[4])
            shift = mathutils.Vector((-cx, -cy, -raw_bb[2]))

            def _shift_roots(c):
                for o in c.objects:
                    if o.parent is None:
                        o.location = o.location + shift
                for sc in c.children:
                    if not is_hidden_proto_collection(sc):
                        _shift_roots(sc)

            _shift_roots(proto_col)
            bpy.context.view_layer.update()

    # Keep prototype root excluded from active view layer so raw prototypes never render directly.
    set_collection_excluded(PROTO_ROOT_NAME, exclude=True)

    mesh_cnt, tri_cnt = _proto_mesh_stats(proto_col)
    dims = (
        [round(raw_bb[3] - raw_bb[0], 4), round(raw_bb[4] - raw_bb[1], 4), round(raw_bb[5] - raw_bb[2], 4)]
        if raw_bb else [0.0, 0.0, 0.0]
    )

    placed_name = None
    if do_place:
        emp, err = place_instance_impl(
            proto_col.name,
            name=inst_name,
            collection=collection,
            loc=params.get("loc"),
            rot_deg=params.get("rot_deg"),
            scale=params.get("scale", 1.0),
        )
        if err:
            return {"error": err}
        placed_name = emp.name

    return {
        "success": True,
        "asset_name": asset_name,
        "proto_collection": proto_col.name,
        "instance_name": placed_name,
        "dims": dims,
        "raw_bbox": [round(v, 5) for v in raw_bb] if raw_bb else None,
        "normalized": normalize and not reused,
        "reused": reused,
        "mesh_count": mesh_cnt,
        "unique_tris": tri_cnt,
        "path": path,
    }


def place_instance(params):
    """Place a new Collection Instance Empty of an existing prototype collection."""
    proto = (params.get("proto") or params.get("asset_name") or params.get("proto_collection") or "").strip()
    if not proto:
        return {"error": "place_instance requires `proto` (or `asset_name`)"}
    try:
        emp, err = place_instance_impl(
            proto,
            name=(params.get("name") or params.get("instance_name") or "").strip(),
            collection=(params.get("collection") or "").strip(),
            loc=params.get("loc"),
            rot_deg=params.get("rot_deg"),
            scale=params.get("scale", 1.0),
        )
    except Exception as e:
        return {"error": f"place_instance failed: {e}"}
    if err:
        return {"error": err}
    bb = world_bbox(emp)
    return {
        "success": True,
        "instance_name": emp.name,
        "proto_collection": emp.instance_collection.name,
        "location": [round(float(v), 4) for v in emp.location],
        "dims": [round(bb[i + 3] - bb[i], 4) for i in range(3)],
    }


def export_mesh(params):
    """Export scene or selected targets to .glb, .gltf, .obj, .fbx, .stl, .usd, .usda, or .usdc."""
    path = os.path.abspath(os.path.expanduser((params.get("path") or "").strip()))
    if not path:
        return {"error": "export requires `path`"}
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".glb", ".gltf", ".obj", ".fbx", ".stl", ".usd", ".usda", ".usdc"):
        return {"error": f"unsupported export format '{ext}'; supported: .glb, .gltf, .obj, .fbx, .stl, .usd, .usda, .usdc"}
    os.makedirs(os.path.dirname(path), exist_ok=True)

    targets = params.get("targets")
    use_sel = bool(targets)
    saved_sel = list(bpy.context.selected_objects)
    saved_active = bpy.context.view_layer.objects.active
    exported = []
    try:
        if use_sel:
            objs, err = resolve_targets(targets, include_instances=True)
            if err:
                return {"error": err}
            if bpy.context.active_object and bpy.context.active_object.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            bpy.ops.object.select_all(action='DESELECT')
            for o in objs:
                o.select_set(True)
            bpy.context.view_layer.objects.active = objs[0]
            exported = [o.name for o in objs]
        else:
            exported = [o.name for o in bpy.context.scene.objects if o.type == 'MESH']

        if ext == ".glb":
            bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', use_selection=use_sel)
        elif ext == ".gltf":
            bpy.ops.export_scene.gltf(filepath=path, export_format='GLTF_SEPARATE', use_selection=use_sel)
        elif ext == ".obj":
            bpy.ops.wm.obj_export(filepath=path, export_selected_objects=use_sel)
        elif ext == ".fbx":
            bpy.ops.export_scene.fbx(filepath=path, use_selection=use_sel)
        elif ext == ".stl":
            bpy.ops.wm.stl_export(filepath=path, export_selected_objects=use_sel)
        elif ext in (".usd", ".usda", ".usdc"):
            bpy.ops.wm.usd_export(filepath=path, selected_objects_only=use_sel)
    except Exception as e:
        return {"error": f"export failed: {e}"}
    finally:
        if use_sel:
            try:
                bpy.ops.object.select_all(action='DESELECT')
                for o in saved_sel:
                    if o.name in bpy.data.objects:
                        o.select_set(True)
                if saved_active and saved_active.name in bpy.data.objects:
                    bpy.context.view_layer.objects.active = saved_active
            except Exception:
                pass

    if not os.path.isfile(path):
        return {"error": f"export finished without creating {path}"}
    return {
        "success": True,
        "path": path,
        "format": ext,
        "bytes": os.path.getsize(path),
        "exported": exported,
    }


TOOLS = {
    "save_design": save_design,
    "open_design": open_design,
    "list_designs": list_designs,
    "import_mesh": import_mesh,
    "import_asset": import_asset,
    "place_instance": place_instance,
    "export_mesh": export_mesh,
}
