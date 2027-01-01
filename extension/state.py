"""Module-wide mutable state for Blender Buttons v2.

Owns:
- Port discovery range (8765..8784) & request queue
- History log, redo stack, checkpoints, and undo priming
- External-mutation interlock (SPEC-15): hash/diff of live scene vs clean baseline
"""

import hashlib
import json
import math
import queue
import time

import bpy

PORT = 8765
PORT_MIN = 8765
PORT_MAX = 8785  # exclusive — 20 instance slots

_request_queue = queue.Queue()
_server_thread = None
_server_sock = None
_running = False
_active_job = None         # {"tool": str, "label": str, "started_at": float} while busy on main thread
_last_ping_cache = {}      # snapshot updated on idle pings so busy pings respond off-thread

_history = []
_redo_stack = []
_undo_baseline = None      # sorted object names before first mutating op
_undo_baseline_snap = None # geometry snapshot before first mutating op
_undo_primed = False       # True once an initial undo checkpoint has been pushed
_snapshots = {}         # op_id -> geometry snapshot
_marks = {}             # checkpoint_name -> op_id (or None for baseline)

# ── SPEC-15: external-mutation interlock ──────────────────────────────────────
_clean_snapshot = None
_scene_hash = None
_baseline_ref = None
_world_locked = False
_lock_info = None

_TOUCH = 0.0005  # 0.5 mm
_VSAMPLE_CAP = 150
_MOD_PROP_SKIP = {"show_expanded", "is_active", "use_pin_to_last"}


def _modifier_props(m):
    props = {}
    for p in m.bl_rna.properties:
        k = p.identifier
        if k == "rna_type" or k in _MOD_PROP_SKIP or p.is_readonly:
            continue
        try:
            v = getattr(m, k)
        except Exception:
            continue
        if isinstance(v, (bool, int, str)):
            props[k] = v
        elif isinstance(v, float):
            props[k] = round(v, 6)
        elif hasattr(v, "name"):
            props[k] = v.name
        elif hasattr(v, "__len__"):
            try:
                props[k] = [round(x, 6) if isinstance(x, float) else x for x in v]
            except Exception:
                props[k] = str(v)
    return props


def _object_signature(obj):
    sig = {
        "type": obj.type,
        "loc": [round(float(v), 6) for v in obj.location],
        "rot": [round(math.degrees(float(v)), 4) for v in obj.rotation_euler],
        "scale": [round(float(v), 6) for v in obj.scale],
    }
    mods = getattr(obj, "modifiers", None)
    if mods is not None and len(mods):
        sig["mods"] = [
            {"name": m.name, "type": m.type, "props": _modifier_props(m)}
            for m in mods
        ]
    me = getattr(obj, "data", None)
    if obj.type == 'MESH' and me is not None and hasattr(me, "vertices"):
        verts, edges, faces = me.vertices, me.edges, me.polygons
        if obj.mode == 'EDIT':
            try:
                import bmesh
                bm = bmesh.from_edit_mesh(me)
                bm.verts.ensure_lookup_table()
                verts, edges, faces = bm.verts, bm.edges, bm.faces
            except Exception:
                verts, edges, faces = me.vertices, me.edges, me.polygons
        n = len(verts)
        sig["vcount"] = n
        sig["ecount"] = len(edges)
        sig["fcount"] = len(faces)
        step = max(1, n // _VSAMPLE_CAP)
        sig["vstep"] = step
        sig["vsample"] = [
            [round(float(c), 6) for c in verts[i].co]
            for i in range(0, n, step)
        ]
    return sig


def capture_geometry_snapshot():
    snap = {}
    try:
        scene = bpy.context.scene
        if scene is None:
            return snap
        for o in scene.objects:
            snap[o.name] = _object_signature(o)
    except Exception:
        pass
    return snap


def _hash_snapshot(snap):
    return hashlib.md5(json.dumps(snap, sort_keys=True).encode()).hexdigest()


def set_clean_baseline(snap=None, ref=None):
    global _clean_snapshot, _scene_hash, _baseline_ref
    if snap is None:
        snap = capture_geometry_snapshot()
    _clean_snapshot = snap
    _scene_hash = _hash_snapshot(snap)
    _baseline_ref = ref or {}


def _mods_index(mods):
    return {m["name"]: m for m in (mods or [])}


def _modifier_changes(old_mods, new_mods):
    o, n = _mods_index(old_mods), _mods_index(new_mods)
    added = sorted(set(n) - set(o))
    removed = sorted(set(o) - set(n))
    changed = []
    for name in sorted(set(o) & set(n)):
        if o[name].get("type") != n[name].get("type"):
            changed.append({"name": name, "params": ["type"]})
            continue
        op, np_ = o[name].get("props", {}), n[name].get("props", {})
        keys = sorted(k for k in set(op) | set(np_) if op.get(k) != np_.get(k))
        if keys:
            changed.append({"name": name, "params": keys})
    return added, removed, changed


def _diff_snapshots(old, new):
    old_names, new_names = set(old), set(new)
    changed = []
    for name in sorted(old_names & new_names):
        o, n = old[name], new[name]
        kinds = []
        dloc = math.dist(o["loc"], n["loc"])
        if dloc > _TOUCH:
            kinds.append(f"moved {round(dloc * 1000, 1)}mm")
        drot = max((abs(a - b) for a, b in zip(o["rot"], n["rot"])), default=0.0)
        if drot > 0.1:
            kinds.append(f"rotated {round(drot, 1)}deg")
        dscl = max((abs(a - b) for a, b in zip(o["scale"], n["scale"])), default=0.0)
        if dscl > 0.001:
            kinds.append("scaled")
        topo = []
        for key, word in (("vcount", "verts"), ("ecount", "edges"), ("fcount", "faces")):
            if key in o and key in n and o[key] != n[key]:
                topo.append(f"{n[key] - o[key]:+d} {word}")
        if topo:
            kinds.append("topology " + "/".join(topo))
        elif (o.get("vcount") == n.get("vcount") and o.get("vsample") and n.get("vsample")
                and len(o["vsample"]) == len(n["vsample"])):
            maxd = max(
                (math.dist(a, b) for a, b in zip(o["vsample"], n["vsample"])),
                default=0.0,
            )
            if maxd > _TOUCH:
                kinds.append(f"deformed {round(maxd * 1000, 1)}mm")
        added_m, removed_m, changed_m = _modifier_changes(o.get("mods"), n.get("mods"))
        if added_m:
            kinds.append("+modifier " + ", ".join(added_m))
        if removed_m:
            kinds.append("-modifier " + ", ".join(removed_m))
        for cm in changed_m:
            shown = ", ".join(cm["params"][:4]) + ("…" if len(cm["params"]) > 4 else "")
            kinds.append(f"modifier {cm['name']} retuned ({shown})")
        if kinds:
            changed.append({"object": name, "kinds": kinds})
    return {
        "added": sorted(new_names - old_names),
        "removed": sorted(old_names - new_names),
        "changed": changed,
    }


def rich_diff(old, new, only=None):
    names = set(old) | set(new)
    if only:
        names = {x for x in names if only.lower() in x.lower()}
    out = []
    for name in sorted(names):
        o, n = old.get(name), new.get(name)
        if o is None:
            out.append({"object": name, "status": "added", "type": (n or {}).get("type")})
            continue
        if n is None:
            out.append({"object": name, "status": "removed", "type": o.get("type")})
            continue
        c = {}
        dloc = math.dist(o["loc"], n["loc"])
        if dloc > _TOUCH:
            c["moved_mm"] = round(dloc * 1000, 1)
        drot = max((abs(a - b) for a, b in zip(o["rot"], n["rot"])), default=0.0)
        if drot > 0.1:
            c["rotated_deg"] = round(drot, 1)
        if any(abs(a - b) > 0.001 for a, b in zip(o["scale"], n["scale"])):
            c["scale"] = {"from": o["scale"], "to": n["scale"]}
        topo = {}
        for key, word in (("vcount", "verts"), ("ecount", "edges"), ("fcount", "faces")):
            if key in o and key in n and o[key] != n[key]:
                topo[word] = {"from": o[key], "to": n[key], "delta": n[key] - o[key]}
        if topo:
            c["topology"] = topo
        elif (o.get("vcount") == n.get("vcount") and o.get("vsample") and n.get("vsample")
                and len(o["vsample"]) == len(n["vsample"])):
            maxd = max(
                (math.dist(a, b) for a, b in zip(o["vsample"], n["vsample"])),
                default=0.0,
            )
            if maxd > _TOUCH:
                c["deformed_mm"] = round(maxd * 1000, 1)
        added_m, removed_m, changed_m = _modifier_changes(o.get("mods"), n.get("mods"))
        if added_m or removed_m or changed_m:
            md = {}
            if added_m:
                md["added"] = added_m
            if removed_m:
                md["removed"] = removed_m
            if changed_m:
                oi, ni = _mods_index(o.get("mods")), _mods_index(n.get("mods"))
                md["changed"] = [
                    {
                        "name": cm["name"],
                        "params": {
                            k: {
                                "from": oi[cm["name"]].get("props", {}).get(k),
                                "to": ni[cm["name"]].get("props", {}).get(k),
                            }
                            for k in cm["params"]
                        },
                    }
                    for cm in changed_m
                ]
            c["modifiers"] = md
        if c:
            out.append({"object": name, "status": "changed", "changes": c})
    return out


def detect_external_mutation():
    global _world_locked, _lock_info
    if _scene_hash is None:
        return
    current = capture_geometry_snapshot()
    diverged = _hash_snapshot(current) != _scene_hash
    if not diverged and not _world_locked:
        return
    if diverged:
        _world_locked = True
    ref = _baseline_ref or {}
    _lock_info = {
        "since_op": ref.get("op"),
        "since_label": ref.get("label"),
        **_diff_snapshots(_clean_snapshot or {}, current),
    }


def lock_error(tool):
    info = _lock_info or {}
    lines = [f"  - {c['object']}: {', '.join(c['kinds'])}" for c in info.get("changed", [])]
    lines += [f"  - added: {a}" for a in info.get("added", [])]
    lines += [f"  - removed: {r}" for r in info.get("removed", [])]
    body = "\n".join(lines) or (
        "  - (the scene matches the baseline again — lock stays latched until acknowledged)"
    )
    return {
        "error": (
            "########## WORLD STATE IS DIRTY - ACTION BLOCKED ##########\n"
            f"'{tool}' was ABORTED. The scene changed externally since "
            f"[{info.get('since_op')}] ({info.get('since_label')}):\n"
            f"{body}\n"
            "→ Inspect with `history op=changes` (or `scene op=tree` / `inspect`).\n"
            "→ When re-grounded and ready to mutate, call `history op=acknowledge`.\n"
            "##########################################################"
        ),
        "world_locked": True,
        "mutated": info,
    }


def acknowledge_mutation():
    global _world_locked, _lock_info
    cleared = _lock_info
    was_locked = _world_locked
    _world_locked = False
    _lock_info = None
    set_clean_baseline(ref={"op": None, "label": "your acknowledgement"})
    if not was_locked:
        return {
            "success": True,
            "acknowledged": False,
            "note": "world was already clean — baseline refreshed.",
        }
    return {"success": True, "acknowledged": True, "cleared": cleared}


# Tools that manage their own history entry, undo push/rollback, and baseline sync.
SELF_MANAGED_MUTATORS = {"exec_script"}

NO_LOG_TOOLS = {
    "ping",
    "get_scene_tree",
    "get_blender_status",
    "get_selection",
    "vram_audit",
    "inspect_object",
    "get_history",
    "undo_steps",
    "undo_to",
    "redo_steps",
    "mark_checkpoint",
    "restore_checkpoint",
    "acknowledge_mutation",
    "inspect_changes",
    "diff_since",
    "validate_run",
    "validate_expect",
    "validate_forget",
    "validate_intended",
    "quality_report",
    "list_handles",
    "resolve_handle",
    "accept_handle",
    "lod_open",
    "lod_zoom",
    "lod_up",
    "lod_read",
    "lod_profile",
    "lod_measure",
    "lod_loops",
    "lod_diagnose",
    "lod_status",
    "lod_reset",
    "lod_focus_sheet",
    "render_settings",
    "turnaround_sheet",
    "calibrate_assets",
    "render_to_file",
    "list_designs",
    "open_design",
    "new_scene",
    "exec_script",
}

NON_UNDOABLE_TOOLS = NO_LOG_TOOLS | {
    "describe",
    "distance_between",
    "gap_between",
    "is_aligned",
    "check_symmetry",
    "get_mesh_profile",
    "get_section",
    "get_silhouette",
    "aim_surface",
    "radial_landmark",
    "check_contacts",
    "check_clearance",
    "check_resting",
    "check_framing",
    "check_focus",
    "check_exposure",
    "check_visible",
    "set_viewport_angle",
    "set_viewport_shading",
    "orbit_viewport",
}

NO_STATUS_TOOLS = {
    "ping",
    "get_scene_tree",
    "get_blender_status",
    "get_selection",
    "vram_audit",
    "inspect_object",
    "get_history",
    "mark_checkpoint",
    "inspect_changes",
    "diff_since",
    "validate_run",
    "validate_expect",
    "validate_forget",
    "validate_intended",
    "quality_report",
    "list_handles",
    "resolve_handle",
    "accept_handle",
    "lod_open",
    "lod_zoom",
    "lod_up",
    "lod_read",
    "lod_profile",
    "lod_measure",
    "lod_loops",
    "lod_diagnose",
    "lod_status",
    "lod_reset",
    "lod_focus_sheet",
    "render_settings",
    "turnaround_sheet",
    "calibrate_assets",
    "render_to_file",
    "exec_script",
    "describe",
    "distance_between",
    "gap_between",
    "is_aligned",
    "check_symmetry",
    "get_mesh_profile",
    "get_section",
    "get_silhouette",
    "aim_surface",
    "radial_landmark",
    "check_contacts",
    "check_clearance",
    "check_resting",
    "check_framing",
    "check_focus",
    "check_exposure",
    "check_visible",
}


def reset_history_state():
    global _undo_baseline, _undo_baseline_snap, _undo_primed
    global _clean_snapshot, _scene_hash, _baseline_ref, _world_locked, _lock_info
    _history.clear()
    _redo_stack.clear()
    _snapshots.clear()
    _marks.clear()
    _undo_baseline = None
    _undo_baseline_snap = None
    _undo_primed = False
    _clean_snapshot = None
    _scene_hash = None
    _baseline_ref = None
    _world_locked = False
    _lock_info = None
    try:
        from . import validation
        validation.clear_intents()
    except Exception:
        pass
    try:
        from . import lod
        lod.reset()
    except Exception:
        pass


def scene_object_names():
    return sorted(o.name for o in bpy.context.scene.objects)


def ui_override():
    wm = bpy.context.window_manager
    wins = list(wm.windows) if wm else []
    if not wins:
        return None
    win = wins[0]
    override = {"window": win}
    screen = getattr(win, "screen", None)
    if screen:
        override["screen"] = screen
        area = next((a for a in screen.areas if a.type == 'VIEW_3D'), None)
        if area:
            override["area"] = area
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region:
                override["region"] = region
    return override


def ensure_undo_primed():
    """Ensure the undo stack has at least one baseline checkpoint before a mutation."""
    global _undo_baseline, _undo_baseline_snap, _undo_primed
    if _undo_baseline is None and not _history:
        _undo_baseline = scene_object_names()
        _undo_baseline_snap = capture_geometry_snapshot()
    if not _undo_primed:
        push_undo_step("bb_baseline")
        _undo_primed = True


def log_operation(tool, params, label="", snap=None, extra=None):
    op_id = hashlib.md5(
        f"{tool}{json.dumps(params, sort_keys=True, default=str)}{time.time()}".encode()
    ).hexdigest()[:8]
    entry = {
        "id": op_id,
        "label": label or tool,
        "tool": tool,
        "params": params,
        "objects": scene_object_names(),
        "active": getattr(bpy.context.active_object, "name", None),
    }
    if extra:
        entry.update(extra)
    _history.append(entry)
    if snap is None:
        snap = capture_geometry_snapshot()
    _snapshots[op_id] = snap
    if not _world_locked:
        set_clean_baseline(snap, ref={"op": op_id, "label": label or tool})
    _redo_stack.clear()
    return op_id


def push_undo_step(message):
    try:
        override = ui_override()
        if override:
            with bpy.context.temp_override(**override):
                bpy.ops.ed.undo_push(message=str(message)[:64])
        else:
            bpy.ops.ed.undo_push(message=str(message)[:64])
    except Exception:
        pass


def push_undo(_label):
    """Compat shim for ported modules; dispatch handles undo pushes centrally."""
    return

