"""Phased Python/bpy execution engine (`exec_script`) + `bb` helper namespace.

Key v2 upgrades over v1's script_api.py:
- Always executes with __name__ == "__main__" (and __file__ when path= is given).
- Captures real pre/post scene snapshots so raw bpy/bmesh/runpy scripts report
  exact `created`, `touched`, `deleted`, `new_materials`, and `new_collections`.
- Captures stdout/stderr in the receipt.
- Single transactional undo step on commit; automatic rollback on exception,
  dry_run=True, or strict=True validation failure.
- Automatically re-syncs SPEC-15 baseline on commit so subsequent calls are never
  falsely blocked by the external-mutation interlock.
- Injects `bb` helper namespace for ergonomic grounding, placement, safe collection
  hiding, Blender 5.3-clean materials/sockets, and Cycles GPU setup.
"""

import contextlib
import io
import math
import os
import random
import sys
import time
import traceback

import bmesh
import bpy
import mathutils

from . import quality, state, validation
from .common import (
    eval_world_bbox,
    eval_world_center,
    object_bvh,
    sample_world_vertices,
    set_collection_excluded,
    world_bbox,
    world_center,
)


def _as_obj(obj_or_name):
    if isinstance(obj_or_name, str):
        obj = bpy.data.objects.get(obj_or_name)
        if obj is None:
            raise ValueError(f"Object '{obj_or_name}' not found")
        return obj
    if obj_or_name is None:
        raise ValueError("Object cannot be None")
    return obj_or_name


class BBLodHelpers:
    """Direct access to the multiresolution LOD engine (`bb.lod.*`) inside `exec`."""

    def init(self, target="", levels=2, display_level=None, tags=None):
        from . import lod
        p = {"target": target.name if hasattr(target, "name") else target, "levels": levels}
        if display_level is not None:
            p["display_level"] = display_level
        if tags is not None:
            p["tags"] = tags
        return lod.lod_init(p)

    def create_box(self, name="LODMesh", size_mm=(84.0, 96.0, 26.0), nx=4, ny=3, nz=1, levels=2, tag="base", on_floor=False):
        from . import lod
        return lod.lod_create_box({
            "name": name, "size_mm": list(size_mm), "nx": nx, "ny": ny, "nz": nz,
            "levels": levels, "tag": tag, "on_floor": on_floor,
        })

    def branch(self, target="", faces="", **kwargs):
        from . import lod
        p = {"target": target.name if hasattr(target, "name") else target, "faces": faces}
        p.update(kwargs)
        return lod.lod_branch(p)

    def from_skeleton(self, name="LODSkelMesh", nodes=(), levels=2, branch_smoothing=0.35):
        from . import lod
        return lod.lod_from_skeleton({
            "name": name, "nodes": list(nodes), "levels": levels, "branch_smoothing": branch_smoothing,
        })

    def tag(self, target="", name="", faces="", level=0):
        from . import lod
        return lod.lod_tag({
            "target": target.name if hasattr(target, "name") else target,
            "name": name, "faces": faces, "level": level,
        })

    def set_level(self, target="", display_level=None, max_level=None):
        from . import lod
        p = {"target": target.name if hasattr(target, "name") else target}
        if display_level is not None:
            p["display_level"] = display_level
        if max_level is not None:
            p["max_level"] = max_level
        return lod.lod_set_level(p)

    def open(self, target="", level=0, **kwargs):
        from . import lod
        p = {"target": target.name if hasattr(target, "name") else target, "level": level}
        p.update(kwargs)
        return lod.lod_open(p)

    def zoom(self, faces="", window_id="", **kwargs):
        from . import lod
        p = {"faces": faces, "window_id": window_id}
        p.update(kwargs)
        return lod.lod_zoom(p)

    def up(self):
        from . import lod
        return lod.lod_up({})

    def read(self, window_id=""):
        from . import lod
        return lod.lod_read({"window_id": window_id})

    def edit(self, window_id="", **kwargs):
        from . import lod
        p = {"window_id": window_id}
        p.update(kwargs)
        return lod.lod_edit(p)

    def status(self, target=""):
        from . import lod
        return lod.lod_status({"target": target.name if hasattr(target, "name") else target})

    def view(self, window_id="", **kwargs):
        from . import inspect_render
        p = {"window_id": window_id}
        p.update(kwargs)
        return inspect_render.lod_focus_sheet(p)


class BBHelpers:
    """Ergonomic helpers injected as `bb` into every `exec` call."""

    def __init__(self):
        self.lod = BBLodHelpers()

    def bbox(self, obj_or_name):
        """World-space bbox as 6-tuple (xmin, ymin, zmin, xmax, ymax, zmax). Instance-aware."""
        return world_bbox(_as_obj(obj_or_name))

    def eval_bbox(self, obj_or_name):
        """Evaluated world-space bbox as 6-tuple (xmin, ymin, zmin, xmax, ymax, zmax). Instance-aware."""
        return eval_world_bbox(_as_obj(obj_or_name))

    def center(self, obj_or_name, evaluated=True):
        o = _as_obj(obj_or_name)
        return eval_world_center(o) if evaluated else world_center(o)

    def rest_on(self, obj_or_name, target=None, z=None, offset=0.0):
        """Seat obj (MESH or Collection Instance) cleanly onto target's BVH surface, onto the
        actual surface below via scene raycast (when target=None and z=None), or onto world plane z."""
        obj = _as_obj(obj_or_name)
        bpy.context.view_layer.update()
        bb = eval_world_bbox(obj)
        zmin = bb[2]

        if target is None:
            if z is None:
                from .scene_ops import _cast_min_hit, _face_ray_origins
                deps = bpy.context.evaluated_depsgraph_get()
                down = mathutils.Vector((0.0, 0.0, -1.0))
                orig = _face_ray_origins(bb, down, grid=3, push=0.002)
                hit = _cast_min_hit(deps, orig, down, max_dist=10.0)
                support_z = float(hit[1].z) if hit is not None else 0.0
            else:
                support_z = float(z)
            dz = (support_z + float(offset)) - zmin
            obj.location.z += dz
            bpy.context.view_layer.update()
            return {"object": obj.name, "support_z": round(support_z, 5), "shifted_z": round(dz, 5)}

        tgt = _as_obj(target)
        bvh = object_bvh(tgt)
        if bvh is None:
            support_z = eval_world_bbox(tgt)[5]
            dz = (support_z + float(offset)) - zmin
            obj.location.z += dz
            bpy.context.view_layer.update()
            return {"object": obj.name, "support_z": round(support_z, 5), "shifted_z": round(dz, 5)}

        world_pts = sample_world_vertices(obj, max_pts=800)

        tbb = eval_world_bbox(tgt)
        down = mathutils.Vector((0.0, 0.0, -1.0))
        # First cast from slightly above each vertex's own Z (so tilted objects resting on
        # a rim hit the rim below them without hitting an overhang far above).
        required_dz = None
        best_support_z = None
        for p in world_pts:
            loc = bvh.ray_cast(mathutils.Vector((p.x, p.y, p.z + 0.05)), down)[0]
            if loc is not None and loc.z <= tbb[5] + 0.01:
                req = loc.z - p.z
                if required_dz is None or req > required_dz:
                    required_dz = req
                    best_support_z = loc.z

        if required_dz is None:
            # Fallback: cast straight down from above the target bbox center
            cx, cy = (bb[0] + bb[3]) * 0.5, (bb[1] + bb[4]) * 0.5
            loc = bvh.ray_cast(mathutils.Vector((cx, cy, tbb[5] + 1.0)), down)[0]
            best_support_z = loc.z if loc is not None else tbb[5]
            required_dz = best_support_z - zmin

        dz = required_dz + float(offset)
        obj.location.z += dz
        bpy.context.view_layer.update()
        return {"object": obj.name, "support_z": round(best_support_z, 5), "shifted_z": round(dz, 5)}

    def snap_to_surface(self, obj_or_name, target, direction=(0.0, 0.0, -1.0), offset=0.0):
        """Cast from obj's evaluated center along direction onto target's BVH surface."""
        obj = _as_obj(obj_or_name)
        tgt = _as_obj(target)
        bvh = object_bvh(tgt)
        if bvh is None:
            raise ValueError(f"Target '{tgt.name}' has no mesh geometry")
        d = mathutils.Vector(direction).normalized()
        c = mathutils.Vector(eval_world_center(obj))
        # Cast forward; if missed, try casting from slightly behind center
        hit, normal, _idx, _dist = bvh.ray_cast(c - d * 0.5, d)
        if hit is None:
            hit, normal, _idx, _dist = bvh.find_nearest(c)
        if hit is None:
            raise RuntimeError(f"Could not snap '{obj.name}' onto '{tgt.name}'")
        n = normal.normalized() if normal is not None and normal.length > 1e-8 else -d
        target_pt = hit + n * float(offset)
        obj.location += target_pt - c
        bpy.context.view_layer.update()
        return {"object": obj.name, "hit": [round(x, 5) for x in target_pt], "normal": [round(x, 4) for x in n]}

    def hide_collection(self, name, hide=True):
        """Exclude/include a collection in the active view layer without breaking GN Collection Info."""
        ok, err = set_collection_excluded(name, exclude=bool(hide))
        if not ok:
            raise ValueError(err)
        return {"collection": name, "excluded": bool(hide)}

    def ensure_material(self, name, base_color=None, roughness=None, metallic=None):
        """Create or retrieve a Principled BSDF material without Blender 5.3 deprecation warnings."""
        mat = bpy.data.materials.get(name)
        if mat is None:
            mat = bpy.data.materials.new(name=name)
        if mat.node_tree is None:
            mat.use_nodes = True
        nt = mat.node_tree
        nodes = nt.nodes
        links = nt.links
        bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
        if bsdf is None:
            nodes.clear()
            out = nodes.new('ShaderNodeOutputMaterial')
            out.location = (300, 0)
            bsdf = nodes.new('ShaderNodeBsdfPrincipled')
            bsdf.location = (0, 0)
            links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
        if base_color is not None:
            col = list(base_color)
            if len(col) == 3:
                col.append(1.0)
            bsdf.inputs['Base Color'].default_value = col
        if roughness is not None:
            bsdf.inputs['Roughness'].default_value = float(roughness)
        if metallic is not None:
            bsdf.inputs['Metallic'].default_value = float(metallic)
        return mat, bsdf, nodes, links

    def socket(self, node, name, sock_type=None, is_output=False):
        """Select a node input/output socket by name AND optional .type (avoids 5.x duplicate-name bugs)."""
        coll = node.outputs if is_output else node.inputs
        if sock_type is not None:
            want = str(sock_type).upper()
            for s in coll:
                if s.name == name and str(s.type).upper() == want:
                    return s
            for s in coll:
                if str(s.type).upper() == want:
                    return s
        if name in coll:
            return coll[name]
        raise KeyError(
            f"Socket {name!r} (type={sock_type!r}) not found on {node.bl_idname}; "
            f"available: {[(s.name, s.type) for s in coll]}"
        )

    def set_cycles_gpu(self, samples=64, denoise=True, view_transform='AgX',
                       look='AgX - Medium High Contrast', exposure=0.0, texture_limit=None):
        """Configure Cycles with the best available GPU backend, OIDN denoising, AgX, and optional texture limit."""
        scene = bpy.context.scene
        scene.render.engine = 'CYCLES'
        scene.cycles.samples = int(samples)
        scene.cycles.use_denoising = bool(denoise)
        if denoise:
            try:
                scene.cycles.denoiser = 'OPENIMAGEDENOISE'
            except TypeError:
                pass
        if texture_limit is not None and hasattr(scene.cycles, 'texture_limit_render'):
            scene.render.use_simplify = True
            scene.cycles.texture_limit_render = str(texture_limit)

        chosen = 'CPU'
        gpu_names = []
        addon = bpy.context.preferences.addons.get('cycles')
        if addon is not None:
            prefs = addon.preferences
            for backend in ('OPTIX', 'CUDA', 'HIP', 'METAL', 'ONEAPI'):
                try:
                    prefs.compute_device_type = backend
                except TypeError:
                    continue
                for refresh in ('refresh_devices', 'get_devices'):
                    fn = getattr(prefs, refresh, None)
                    if fn is not None:
                        try:
                            fn()
                            break
                        except Exception:
                            pass
                matching = [d for d in getattr(prefs, 'devices', []) if d.type == backend]
                if matching:
                    for d in prefs.devices:
                        d.use = (d.type == backend)
                    gpu_names = [d.name for d in matching]
                    chosen = backend
                    break

        scene.cycles.device = 'GPU' if chosen != 'CPU' else 'CPU'
        vs = scene.view_settings
        try:
            vs.view_transform = view_transform
        except TypeError:
            pass
        try:
            vs.look = look
        except TypeError:
            pass
        vs.exposure = float(exposure)
        return {"engine": "CYCLES", "backend": chosen, "gpus": gpu_names, "samples": int(samples)}

    def feel(self, op, **kwargs):
        """Run a v2 feel/introspect/query read directly from Python."""
        from . import introspect, queries
        dispatch = {
            "describe": queries.describe,
            "distance": queries.distance_between,
            "gap": queries.gap_between,
            "aligned": queries.is_aligned,
            "symmetry": queries.check_symmetry,
            "profile": queries.get_mesh_profile,
            "section": queries.get_section,
            "silhouette": queries.get_silhouette,
            "aim": queries.aim_surface,
            "radial": queries.radial_landmark,
            "contacts": introspect.check_contacts,
            "clearance": introspect.check_clearance,
            "resting": introspect.check_resting,
            "framing": introspect.check_framing,
            "focus": introspect.check_focus,
            "exposure": introspect.check_exposure,
            "visible": introspect.check_visible,
        }
        fn = dispatch.get(op)
        if fn is None:
            raise ValueError(f"Unknown feel op {op!r}; available: {sorted(dispatch)}")
        return fn(kwargs)

    def validate(self, targets=None, include_quality=True, verbose=False):
        t = [targets] if isinstance(targets, str) else targets
        return validation.run_validate(
            touched_names=t,
            scene_wide=not t,
            verbose=verbose,
            include_quality=include_quality,
        )

    def quality(self, targets=None):
        p = {"targets": targets} if targets else {}
        return quality.quality_report(p)

    def handle(self, name):
        from . import handles
        return handles.resolve_handle({"name": name})

    def handles(self):
        from . import handles
        return handles.list_handles({})

    def expect(self, a, b="", reason="", check="clipping", max_depth=None):
        return validation.add_intent(a, b, reason, check=check, source="agent", max_depth=max_depth)

    def inspect_object(self, obj_or_name=None):
        """Return deep modifier, shader, vertex-group, UV, and shape-key dossier for an object."""
        from . import scene_ops
        name = obj_or_name.name if hasattr(obj_or_name, "name") else (obj_or_name or "")
        return scene_ops.inspect_object({"target": name})

    def inspect_material(self, mat_or_name):
        """Return shader node-graph summary for a material or material name."""
        from . import scene_ops
        mat = bpy.data.materials.get(mat_or_name) if isinstance(mat_or_name, str) else mat_or_name
        if mat is None:
            raise ValueError(f"Material {mat_or_name!r} not found")
        return scene_ops.inspect_material_data(mat)

    def import_asset(self, path, name="", collection="", normalize=True, place=True,
                     loc=(0.0, 0.0, 0.0), rot_deg=(0.0, 0.0, 0.0), scale=1.0, reuse=True):
        """Import USD/GLB/FBX/OBJ/STL into an isolated `_BB_Prototypes/Proto_<name>` collection."""
        from . import files
        return files.import_asset({
            "path": path,
            "name": name,
            "collection": collection,
            "normalize": normalize,
            "place": place,
            "loc": loc,
            "rot_deg": rot_deg,
            "scale": scale,
            "reuse": reuse,
        })

    def place_instance(self, proto, name="", collection="", loc=(0.0, 0.0, 0.0),
                       rot_deg=(0.0, 0.0, 0.0), scale=1.0):
        """Place a new Collection Instance Empty of an existing `Proto_<name>` collection."""
        from . import files
        return files.place_instance({
            "proto": proto,
            "name": name,
            "collection": collection,
            "loc": loc,
            "rot_deg": rot_deg,
            "scale": scale,
        })

    def selection(self, max_dist=5.0):
        """Read live viewport selection with exact instance-aware dims and 6-way surface gaps."""
        from . import scene_ops
        return scene_ops.get_selection({"max_dist": max_dist})

    def snap_flush(self, targets=None, direction="auto", offset=0.002, grid=3):
        """Multi-point raycast flush snap against nearest wall/surface (avoids proud trim clipping)."""
        from . import scene_ops
        t = targets.name if hasattr(targets, "name") else targets
        return scene_ops.snap_flush({
            "targets": t,
            "direction": direction,
            "offset": offset,
            "grid": grid,
        })

    def dedup_images(self):
        """Deduplicate identical file-backed images and remap material/node-group nodes."""
        from . import scene_ops
        return scene_ops.dedup_images({})

    def vram_audit(self):
        """Estimate raw RGBA image VRAM usage, duplicate textures, and unique triangle count."""
        from . import scene_ops
        return scene_ops.vram_audit({})


def _undo_once():
    override = state.ui_override()
    if override:
        with bpy.context.temp_override(**override):
            bpy.ops.ed.undo()
    else:
        bpy.ops.ed.undo()


def _ensure_object_mode():
    try:
        active = bpy.context.active_object
        if active is not None and active.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
    except Exception:
        pass


def _rollback_to_snapshot(pre_hash):
    """Unwind undo stack back to pre_hash (handles scripts that pushed extra bpy.ops undo steps)."""
    _ensure_object_mode()
    # Push the current dirty state so the first undo actually reverts bmesh/bpy.data edits.
    state.push_undo_step("bb_rollback_tmp")
    for step in range(1, 25):
        try:
            _undo_once()
        except Exception:
            break
        cur_hash = state._hash_snapshot(state.capture_geometry_snapshot())
        if cur_hash == pre_hash:
            return True, step
    return False, 24


def _trim(text, limit=4000):
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... (truncated, {len(text)} total chars)"


def exec_script(params):
    """Execute a Python/bpy phase script with diffing, validation, undo/rollback, and baseline sync."""
    code = params.get("code")
    path = params.get("path")
    label = (params.get("label") or "").strip()
    dry_run = bool(params.get("dry_run", False))
    strict = bool(params.get("strict", False))
    do_validate = bool(params.get("validate", True))

    if bool(code) == bool(path):
        return {"error": "Pass exactly one of `code` or `path`."}

    abs_path = None
    filename = "<bb_exec>"
    if path:
        abs_path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(abs_path):
            return {"error": f"Script file not found: {abs_path}"}
        with open(abs_path, "r", encoding="utf-8") as fh:
            source = fh.read()
        filename = abs_path
        if not label:
            label = f"exec {os.path.basename(abs_path)}"
    else:
        source = str(code)
        if not label:
            label = "exec inline"

    # Pre-exec object-mode normalization and undo baseline priming
    _ensure_object_mode()
    state.ensure_undo_primed()

    before_snap = state.capture_geometry_snapshot()
    pre_hash = state._hash_snapshot(before_snap)
    before_mats = set(bpy.data.materials.keys())
    before_cols = set(bpy.data.collections.keys())

    env = {
        "__name__": "__main__",
        "__builtins__": __builtins__,
        "bpy": bpy,
        "bmesh": bmesh,
        "mathutils": mathutils,
        "math": math,
        "random": random,
        "bb": BBHelpers(),
    }
    sys_path_added = False
    if abs_path:
        env["__file__"] = abs_path
        script_dir = os.path.dirname(abs_path)
        if script_dir and script_dir not in sys.path:
            sys.path.insert(0, script_dir)
            sys_path_added = True

    buf = io.StringIO()
    err_msg = None
    tb_short = ""
    t0 = time.perf_counter()
    try:
        compiled = compile(source, filename, "exec")
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            exec(compiled, env, env)
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        tb_lines = traceback.format_exc().splitlines()
        tb_short = "\n".join(tb_lines[-10:])
    finally:
        if sys_path_added:
            try:
                sys.path.remove(os.path.dirname(abs_path))
            except ValueError:
                pass
    duration = round(time.perf_counter() - t0, 3)

    _ensure_object_mode()
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass

    after_snap = state.capture_geometry_snapshot()
    diff = state._diff_snapshots(before_snap, after_snap)
    created = diff["added"]
    deleted = diff["removed"]
    touched = [c["object"] for c in diff["changed"]]
    new_mats = sorted(set(bpy.data.materials.keys()) - before_mats)
    new_cols = sorted(set(bpy.data.collections.keys()) - before_cols)
    stdout_text = _trim(buf.getvalue())

    # If the script raised an error, roll back cleanly.
    if err_msg is not None:
        rb_ok, rb_steps = _rollback_to_snapshot(pre_hash)
        return {
            "success": False,
            "error": err_msg,
            "traceback": tb_short,
            "duration_s": duration,
            "rolled_back": rb_ok,
            "rollback_steps": rb_steps,
            "rollback_reason": "exception",
            "stdout": stdout_text,
            "created": created,
            "touched": touched,
            "deleted": deleted,
        }

    # Scoped validation + quality summary for newly created/touched meshes.
    vres = None
    q_summary = ""
    mutated_meshes = []
    for name in created + touched:
        obj = bpy.data.objects.get(name)
        if obj is not None and obj.type == 'MESH' and name not in mutated_meshes:
            mutated_meshes.append(name)

    if do_validate and mutated_meshes:
        try:
            vres = validation.run_validate(touched_names=mutated_meshes, include_quality=True)
            q_summary = vres.get("quality_summary", "")
        except Exception as ve:
            vres = {"off": False, "passed": None, "line": f"validate: error ({ve})"}

    # Handle dry_run rollback
    if dry_run:
        rb_ok, rb_steps = _rollback_to_snapshot(pre_hash)
        return {
            "success": True,
            "dry_run": True,
            "rolled_back": rb_ok,
            "rollback_steps": rb_steps,
            "rollback_reason": "dry_run",
            "duration_s": duration,
            "created": created,
            "touched": touched,
            "deleted": deleted,
            "changes": diff["changed"],
            "new_materials": new_mats,
            "new_collections": new_cols,
            "stdout": stdout_text,
            "validate": vres,
            "quality_summary": q_summary,
        }

    # Handle strict validation rollback
    if strict and isinstance(vres, dict) and vres.get("passed") is False:
        rb_ok, rb_steps = _rollback_to_snapshot(pre_hash)
        return {
            "success": False,
            "error": f"strict validation failed — rolled back: {vres.get('line', '')}",
            "rolled_back": rb_ok,
            "rollback_steps": rb_steps,
            "rollback_reason": "strict_validate",
            "duration_s": duration,
            "created": created,
            "touched": touched,
            "deleted": deleted,
            "changes": diff["changed"],
            "new_materials": new_mats,
            "new_collections": new_cols,
            "stdout": stdout_text,
            "validate": vres,
            "quality_summary": q_summary,
        }

    # Commit: record one history entry, push one undo checkpoint, and sync SPEC-15 baseline!
    any_change = bool(created or touched or deleted or new_mats or new_cols)
    op_id = None
    if any_change:
        op_id = state.log_operation(
            "exec_script",
            {"label": label, "path": abs_path},
            label=label,
            snap=after_snap,
            extra={"created": created, "touched": touched, "deleted": deleted},
        )
        state.push_undo_step(f"{op_id}: {label}")
    else:
        # Even if pure metadata/render settings changed, refresh clean baseline so SPEC-15 stays synced.
        if not state._world_locked:
            state.set_clean_baseline(snap=after_snap, ref={"op": None, "label": label})

    return {
        "success": True,
        "dry_run": False,
        "rolled_back": False,
        "op_id": op_id,
        "label": label,
        "duration_s": duration,
        "created": created,
        "touched": touched,
        "deleted": deleted,
        "changes": diff["changed"],
        "new_materials": new_mats,
        "new_collections": new_cols,
        "stdout": stdout_text,
        "validate": vres,
        "quality_summary": q_summary,
    }


TOOLS = {
    "exec_script": exec_script,
}
