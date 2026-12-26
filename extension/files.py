"""Save/open/list .blend files, import meshes/.blend, and export meshes (Blender 5.3)."""

import os

import bpy

from .common import resolve_targets

DESIGNS_DIR = os.path.expanduser("~/blender-designs")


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
    packed = False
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
    bpy.ops.wm.open_mainfile(filepath=path)
    return {"success": True, "opened": path}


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


_IMPORTERS = {
    ".obj": lambda p: bpy.ops.wm.obj_import(filepath=p),
    ".stl": _imp_stl,
    ".ply": _imp_ply,
    ".glb": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".gltf": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".fbx": _imp_fbx,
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


def export_mesh(params):
    """Export scene or selected targets to .glb, .gltf, .obj, .fbx, or .stl."""
    path = os.path.abspath(os.path.expanduser((params.get("path") or "").strip()))
    if not path:
        return {"error": "export requires `path`"}
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".glb", ".gltf", ".obj", ".fbx", ".stl"):
        return {"error": f"unsupported export format '{ext}'; supported: .glb, .gltf, .obj, .fbx, .stl"}
    os.makedirs(os.path.dirname(path), exist_ok=True)

    targets = params.get("targets")
    use_sel = bool(targets)
    saved_sel = list(bpy.context.selected_objects)
    saved_active = bpy.context.view_layer.objects.active
    exported = []
    try:
        if use_sel:
            objs, err = resolve_targets(targets)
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
    "export_mesh": export_mesh,
}
