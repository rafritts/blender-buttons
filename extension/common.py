"""Shared geometry, evaluation, visibility, and material helpers for v2."""

import math

import bmesh
import bpy
import mathutils
from mathutils.bvhtree import BVHTree


def is_collection_instance(obj):
    """True if obj is an Empty instancing a Collection (e.g. USD scene instance or asset kit)."""
    return (
        obj is not None
        and obj.type == 'EMPTY'
        and obj.instance_type == 'COLLECTION'
        and obj.instance_collection is not None
    )


def is_hidden_proto_collection(col):
    """True for USD / Blender Buttons hidden internal prototype sub-collections."""
    return (
        col is not None
        and (col.name == "prototypes" or col.name.startswith(("prototypes.", "usd_proto_", "_BB_Prototypes")))
    )


def _iter_world_meshes_tree(obj, parent_mat, depth=0):
    if depth > 12 or obj is None:
        return
    mat = parent_mat @ obj.matrix_local
    if obj.type == 'MESH' and obj.data is not None and len(obj.data.vertices) > 0:
        yield (obj, mat)
    elif is_collection_instance(obj):
        icol = obj.instance_collection
        offset_mat = mat @ mathutils.Matrix.Translation(-icol.instance_offset)
        for child in icol.objects:
            if child.parent is None:
                yield from _iter_world_meshes_tree(child, offset_mat, depth + 1)
        for sub in icol.children:
            if not is_hidden_proto_collection(sub):
                for child in sub.objects:
                    if child.parent is None:
                        yield from _iter_world_meshes_tree(child, offset_mat, depth + 1)
    for ch in obj.children:
        yield from _iter_world_meshes_tree(ch, mat, depth + 1)


def iter_world_meshes(obj, parent_mat=None, depth=0):
    """Yield (mesh_obj, world_matrix) recursively across MESH, parented hierarchies, and Collection Instances."""
    if obj is None or depth > 12:
        return
    if parent_mat is None:
        base = obj.parent.matrix_world.copy() if obj.parent is not None else mathutils.Matrix.Identity(4)
    else:
        base = parent_mat
    yield from _iter_world_meshes_tree(obj, base, depth)


def _instance_world_bbox_fast(obj):
    xs, ys, zs = [], [], []
    for mesh_obj, mat in iter_world_meshes(obj):
        for c in mesh_obj.bound_box:
            w = mat @ mathutils.Vector(c)
            xs.append(w.x)
            ys.append(w.y)
            zs.append(w.z)
    if not xs:
        t = obj.matrix_world.translation
        return float(t.x), float(t.y), float(t.z), float(t.x), float(t.y), float(t.z)
    return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)


def world_bbox(obj):
    """World-space bounding box: (xmin, ymin, zmin, xmax, ymax, zmax).

    Supports MESH objects, Collection Instance Empties, and Empties with mesh children.
    """
    if obj is not None and obj.type != 'MESH' and (is_collection_instance(obj) or obj.children):
        return _instance_world_bbox_fast(obj)
    bb = [obj.matrix_world @ mathutils.Vector(c) for c in obj.bound_box]
    xs = [v.x for v in bb]
    ys = [v.y for v in bb]
    zs = [v.z for v in bb]
    return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)


def world_center(obj):
    xmin, ymin, zmin, xmax, ymax, zmax = world_bbox(obj)
    return ((xmin + xmax) * 0.5, (ymin + ymax) * 0.5, (zmin + zmax) * 0.5)


def world_bbox_corners(obj):
    if obj is not None and obj.type != 'MESH' and (is_collection_instance(obj) or obj.children):
        xmin, ymin, zmin, xmax, ymax, zmax = _instance_world_bbox_fast(obj)
        return [
            mathutils.Vector((x, y, z))
            for x in (xmin, xmax)
            for y in (ymin, ymax)
            for z in (zmin, zmax)
        ]
    return [obj.matrix_world @ mathutils.Vector(c) for c in obj.bound_box]


def eval_world_bbox(obj):
    """World-space bbox of obj's EVALUATED geometry (modifiers + pose + Collection Instances)."""
    try:
        obj.update_tag()
        bpy.context.view_layer.update()
    except Exception:
        pass
    if obj is not None and obj.type != 'MESH' and (is_collection_instance(obj) or obj.children):
        xs, ys, zs = [], [], []
        for mesh_obj, mat in iter_world_meshes(obj):
            verts = mesh_obj.data.vertices
            n = len(verts)
            step = max(1, n // 4000)
            for i in range(0, n, step):
                w = mat @ verts[i].co
                xs.append(w.x)
                ys.append(w.y)
                zs.append(w.z)
        if not xs:
            return world_bbox(obj)
        return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_eval = obj.evaluated_get(depsgraph)
    try:
        me = obj_eval.to_mesh()
    except (RuntimeError, AttributeError):
        return world_bbox(obj)
    if me is None or not me.vertices:
        if me is not None:
            obj_eval.to_mesh_clear()
        return world_bbox(obj)
    mw = obj_eval.matrix_world
    xs, ys, zs = [], [], []
    for v in me.vertices:
        w = mw @ v.co
        xs.append(w.x)
        ys.append(w.y)
        zs.append(w.z)
    obj_eval.to_mesh_clear()
    return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)


def eval_world_center(obj):
    xmin, ymin, zmin, xmax, ymax, zmax = eval_world_bbox(obj)
    return ((xmin + xmax) * 0.5, (ymin + ymax) * 0.5, (zmin + zmax) * 0.5)


def eval_world_bbox_corners(obj):
    xmin, ymin, zmin, xmax, ymax, zmax = eval_world_bbox(obj)
    return [
        mathutils.Vector((x, y, z))
        for x in (xmin, xmax)
        for y in (ymin, ymax)
        for z in (zmin, zmax)
    ]


def sample_world_vertices(obj, max_pts=1200):
    """Sample world-space vertices uniformly across a MESH or Collection Instance."""
    pts = []
    if obj is not None and obj.type != 'MESH' and (is_collection_instance(obj) or obj.children):
        meshes = list(iter_world_meshes(obj))
        total_v = sum(len(mo.data.vertices) for mo, _m in meshes)
        if total_v == 0:
            return []
        stride = max(1, total_v // max(1, max_pts))
        acc = 0
        for mo, mat in meshes:
            vs = mo.data.vertices
            for i in range(0, len(vs)):
                if acc % stride == 0:
                    pts.append(mat @ vs[i].co)
                acc += 1
        return pts[:max_pts]
    bm = eval_world_bmesh(obj)
    if bm is None:
        return []
    verts = [v.co.copy() for v in bm.verts]
    bm.free()
    if len(verts) > max_pts:
        step = max(1, len(verts) // max_pts)
        verts = verts[::step]
    return verts


def eval_world_bmesh(obj, max_faces=None):
    """Return a NEW world-space bmesh of obj's EVALUATED mesh(es). Caller owns .free()."""
    try:
        obj.update_tag()
        bpy.context.view_layer.update()
    except Exception:
        pass
    if obj is not None and obj.type != 'MESH' and (is_collection_instance(obj) or obj.children):
        meshes = list(iter_world_meshes(obj))
        if not meshes:
            return None
        bm = bmesh.new()
        total_f = sum(len(mo.data.polygons) for mo, _m in meshes)
        face_stride = 1 if (not max_faces or total_f <= max_faces) else max(1, total_f // max_faces)
        for mo, mat in meshes:
            me = mo.data
            if face_stride == 1:
                sub = bmesh.new()
                sub.from_mesh(me)
                sub.transform(mat)
                vmap = [bm.verts.new(v.co) for v in sub.verts]
                for f in sub.faces:
                    try:
                        bm.faces.new([vmap[v.index] for v in f.verts])
                    except ValueError:
                        pass
                sub.free()
            else:
                vs = me.vertices
                polys = me.polygons
                vmap = {}
                for pi in range(0, len(polys), face_stride):
                    p = polys[pi]
                    fverts = []
                    for vi in p.vertices:
                        bv = vmap.get(vi)
                        if bv is None:
                            bv = bm.verts.new(mat @ vs[vi].co)
                            vmap[vi] = bv
                        fverts.append(bv)
                    if len(fverts) >= 3:
                        try:
                            bm.faces.new(fverts)
                        except ValueError:
                            pass
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        return bm
    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_eval = obj.evaluated_get(depsgraph)
    try:
        me = obj_eval.to_mesh()
    except (RuntimeError, AttributeError):
        return None
    if me is None:
        return None
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.transform(obj_eval.matrix_world)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    obj_eval.to_mesh_clear()
    return bm


def object_bvh(obj, max_faces=120_000):
    """World-space BVHTree for obj's evaluated mesh (or strided Collection Instance), or None."""
    if obj is not None and obj.type != 'MESH' and (is_collection_instance(obj) or obj.children):
        meshes = list(iter_world_meshes(obj))
        if not meshes:
            return None
        total_f = sum(len(mo.data.polygons) for mo, _m in meshes)
        stride = 1 if total_f <= max_faces else max(1, total_f // max_faces)
        verts = []
        polys = []
        for mo, mat in meshes:
            me = mo.data
            if stride == 1:
                base_idx = len(verts)
                verts.extend((mat @ v.co) for v in me.vertices)
                polys.extend(tuple(base_idx + vi for vi in p.vertices) for p in me.polygons if len(p.vertices) >= 3)
            else:
                vs = me.vertices
                vremap = {}
                for pi in range(0, len(me.polygons), stride):
                    p = me.polygons[pi]
                    if len(p.vertices) < 3:
                        continue
                    fidxs = []
                    for vi in p.vertices:
                        ni = vremap.get(vi)
                        if ni is None:
                            ni = len(verts)
                            verts.append(mat @ vs[vi].co)
                            vremap[vi] = ni
                        fidxs.append(ni)
                    polys.append(tuple(fidxs))
        if not verts or not polys:
            return None
        return BVHTree.FromPolygons(verts, polys, all_triangles=False)
    bm = eval_world_bmesh(obj)
    if bm is None:
        return None
    tree = BVHTree.FromBMesh(bm)
    bm.free()
    return tree


def modifier_stack(obj):
    return [
        {"name": m.name, "type": m.type, "show_viewport": bool(m.show_viewport)}
        for m in obj.modifiers
    ]


def evaluated_differs(obj):
    return any(m.show_viewport for m in obj.modifiers)


def surface_zmin(obj):
    if evaluated_differs(obj):
        return eval_world_bbox(obj)[2]
    return world_bbox(obj)[2]


def evaluated_instance_counts(depsgraph=None):
    """Map emitting original object name -> count of evaluated Geometry Nodes / particle instances."""
    counts = {}
    try:
        dg = depsgraph or bpy.context.evaluated_depsgraph_get()
        for inst in dg.object_instances:
            if inst.is_instance and inst.parent is not None:
                key = inst.parent.original.name
                counts[key] = counts.get(key, 0) + 1
    except Exception:
        pass
    return counts


def evaluated_poly_counts(obj, depsgraph=None):
    """Return (eval_verts, eval_faces, eval_tris) for a mesh object."""
    if obj is None or obj.type != 'MESH':
        return 0, 0, 0
    try:
        dg = depsgraph or bpy.context.evaluated_depsgraph_get()
        obj_eval = obj.evaluated_get(dg)
        me = obj_eval.to_mesh()
        if me is None:
            return 0, 0, 0
        nv = len(me.vertices)
        nf = len(me.polygons)
        nt = sum(max(0, len(p.vertices) - 2) for p in me.polygons)
        obj_eval.to_mesh_clear()
        return nv, nf, nt
    except Exception:
        return 0, 0, 0


def find_layer_collection(layer_coll, name):
    """Recursively find a LayerCollection by collection name."""
    if layer_coll.name == name:
        return layer_coll
    for child in layer_coll.children:
        found = find_layer_collection(child, name)
        if found is not None:
            return found
    return None


def set_collection_excluded(name, exclude=True):
    """Exclude/include a collection in the active view layer (hides without breaking GN Collection Info)."""
    vl = bpy.context.view_layer
    lc = find_layer_collection(vl.layer_collection, name)
    if lc is None:
        return False, f"collection '{name}' not found in active view layer"
    lc.exclude = bool(exclude)
    bpy.context.view_layer.update()
    return True, None


def measurement_provenance(objs, basis="evaluated"):
    tag = f"{basis} geometry"
    mods = []
    for o in objs:
        if o is None:
            continue
        live = [m for m in o.modifiers if m.show_viewport]
        if live:
            mods.append(f"{o.name}: " + ", ".join(f"{m.type} '{m.name}'" for m in live))
    if mods:
        tag += " — modifiers live (" + " · ".join(mods) + ")"
    return tag


def split_target_names(targets):
    if targets is None:
        return None
    items = targets if isinstance(targets, (list, tuple)) else [targets]
    out = []
    for item in items:
        if not isinstance(item, str):
            continue
        out.extend(s.strip() for s in item.split(",") if s.strip())
    return out


def resolve_targets(targets, include_non_mesh=False, include_instances=False):
    if targets is None or targets == "":
        obj = bpy.context.active_object
        if obj is None:
            return None, "No active object and no targets specified"
        return [obj], None

    names = split_target_names(targets)
    if not names:
        return None, "'targets' must be a non-empty string or list of strings"

    objs = []
    seen = set()
    for name in names:
        obj = bpy.data.objects.get(name)
        coll = bpy.data.collections.get(name)
        if obj is None and coll is None:
            return None, f"Target '{name}' not found (no object or collection by that name)"
        if obj is not None and obj.name not in seen:
            objs.append(obj)
            seen.add(obj.name)
        if coll is not None:
            for o in coll.all_objects:
                keep = include_non_mesh or o.type == 'MESH' or (include_instances and is_collection_instance(o))
                if keep and o.name not in seen:
                    objs.append(o)
                    seen.add(o.name)
    return objs, None


def scene_mesh_objects(include_hidden=False):
    objs = [o for o in bpy.context.scene.objects if o.type == 'MESH']
    if include_hidden:
        return objs

    def _hidden(o):
        if o.hide_viewport or o.hide_render:
            return True
        try:
            return o.hide_get()
        except RuntimeError:
            return True

    return [o for o in objs if not _hidden(o)]


def scene_renderable_objects(include_hidden=False):
    """Visible MESH objects plus visible Collection Instance Empties."""
    objs = [o for o in bpy.context.scene.objects if o.type == 'MESH' or is_collection_instance(o)]
    if include_hidden:
        return objs

    def _hidden(o):
        if o.hide_viewport or o.hide_render:
            return True
        try:
            return o.hide_get()
        except RuntimeError:
            return True

    return [o for o in objs if not _hidden(o)]


def resolve_camera(name=None, scene=None):
    scene = scene or bpy.context.scene
    if name:
        cam = bpy.data.objects.get(name)
        if cam is None or cam.type != 'CAMERA':
            return None, f"Camera '{name}' not found"
        return cam, None
    cam = scene.camera
    if cam is not None and cam.type == 'CAMERA':
        return cam, None
    cam = next((o for o in scene.objects if o.type == 'CAMERA'), None)
    if cam is None:
        return None, "no camera in scene (create one or pass camera=<name>)"
    return cam, None


def region_words(bbox, p):
    xmin, ymin, zmin, xmax, ymax, zmax = bbox

    def frac(v, lo, hi):
        return (v - lo) / (hi - lo) if (hi - lo) > 1e-9 else 0.5

    fx, fy, fz = frac(p.x, xmin, xmax), frac(p.y, ymin, ymax), frac(p.z, zmin, zmax)
    w = []
    if fz > 0.66:
        w.append("top")
    elif fz < 0.33:
        w.append("bottom")
    if fx > 0.66:
        w.append("right")
    elif fx < 0.33:
        w.append("left")
    if fy > 0.66:
        w.append("back")
    elif fy < 0.33:
        w.append("front")
    return "-".join(w) if w else "center"


def camera_coverage(scene, cam, obj, evaluated=True):
    from bpy_extras.object_utils import world_to_camera_view
    corners = eval_world_bbox_corners(obj) if evaluated else world_bbox_corners(obj)
    us, vs, depths = [], [], []
    for c in corners:
        co = world_to_camera_view(scene, cam, c)
        us.append(co.x)
        vs.append(co.y)
        depths.append(co.z)
    umin, umax = min(us), max(us)
    vmin, vmax = min(vs), max(vs)
    clipped = []
    if umin < 0.0:
        clipped.append("left")
    if umax > 1.0:
        clipped.append("right")
    if vmin < 0.0:
        clipped.append("bottom")
    if vmax > 1.0:
        clipped.append("top")
    return {
        "frac_w": umax - umin,
        "frac_h": vmax - vmin,
        "u_range": (umin, umax),
        "v_range": (vmin, vmax),
        "depth_range": (min(depths), max(depths)),
        "in_front": any(d > 0 for d in depths),
        "clipped": clipped,
    }


def activate(obj):
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def apply_scale(obj):
    activate(obj)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)


def boundary_loop_count(bm):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    seen = set()
    for e in bm.edges:
        if len(e.link_faces) == 1:
            a, b = e.verts[0].index, e.verts[1].index
            seen.add(a)
            seen.add(b)
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
    return len({find(v) for v in seen})


def mesh_components(bm):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    faced = set()
    for f in bm.faces:
        for v in f.verts:
            faced.add(v.index)
    for e in bm.edges:
        if e.link_faces:
            a, b = e.verts[0].index, e.verts[1].index
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
    return len({find(v) for v in faced}) if faced else 0


def euler_consistent(v, e, f, boundary_loops, components):
    chi = v - e + f
    if components <= 0:
        return True, chi
    g2 = 2 * components - chi - boundary_loops
    return (g2 >= 0 and g2 % 2 == 0), chi


def has_material_slots(obj):
    return obj.data is not None and hasattr(obj.data, "materials")


def material_summary(obj):
    """Readable summary of an object's material slots (Blender 5.3 deprecation-free)."""
    if not has_material_slots(obj):
        return []
    out = []
    for slot_idx, mat in enumerate(obj.data.materials):
        if mat is None:
            out.append({"slot": slot_idx, "name": None})
            continue
        entry = {"slot": slot_idx, "name": mat.name}
        nt = getattr(mat, "node_tree", None)
        if nt is not None:
            bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
            if bsdf is not None:
                def _sock(label):
                    return bsdf.inputs[label] if label in bsdf.inputs else None

                bc = _sock("Base Color")
                if bc is not None:
                    if bc.is_linked:
                        entry["base_color_driven"] = "nodegraph"
                    else:
                        entry["base_color"] = [round(float(c), 3) for c in tuple(bc.default_value)[:4]]
                for key, label in (("metallic", "Metallic"), ("roughness", "Roughness"), ("alpha", "Alpha")):
                    s = _sock(label)
                    if s is None:
                        continue
                    if s.is_linked:
                        entry[f"{key}_driven"] = "nodegraph"
                    else:
                        entry[key] = round(float(s.default_value), 3)
                es = _sock("Emission Strength")
                ec = _sock("Emission Color") or _sock("Emission")
                if (es is not None and not es.is_linked and float(es.default_value) > 0
                        and ec is not None and not ec.is_linked
                        and any(float(c) > 1e-4 for c in tuple(ec.default_value)[:3])):
                    entry["emission_strength"] = round(float(es.default_value), 3)
                    entry["emission_color"] = [round(float(c), 3) for c in tuple(ec.default_value)[:4]]
        out.append(entry)
    return out


def linked_status(obj):
    import os
    data = getattr(obj, "data", None)
    lib = obj.library or (data.library if data is not None else None)
    if lib is None:
        return None
    fname = os.path.basename(lib.filepath) if lib.filepath else "?"
    tag = "override" if obj.override_library is not None else "lib"
    return f"{tag}:{fname}"


def subdiv_floor_caveat(obj):
    if obj is None:
        return None
    live = sorted({
        m.type for m in obj.modifiers
        if m.show_viewport and m.type in {"SUBSURF", "MULTIRES"}
    })
    if not live:
        return None
    return (
        f"'{obj.name}' has a live {'/'.join(live)} modifier — its evaluated interior "
        "floor can sit off the editable cage; confirm with a side view if needed."
    )

