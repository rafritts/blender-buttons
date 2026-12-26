"""History readback, undo/redo, checkpoints, diff, and SPEC-15 acknowledge."""

import bpy

from . import state


def get_history(params=None):
    return {
        "success": True,
        "history": state._history,
        "count": len(state._history),
        "redo_available": len(state._redo_stack),
        "marks": dict(state._marks),
    }


def _step_op(op_name):
    op = getattr(bpy.ops.ed, op_name)
    override = state.ui_override()
    if override:
        with bpy.context.temp_override(**override):
            op()
    else:
        op()


def _verify(target_objects):
    if target_objects is None:
        return [], []
    live = set(o.name for o in bpy.context.scene.objects)
    expected = set(target_objects)
    return sorted(expected - live), sorted(live - expected)


def _rebaseline_after_history(action):
    if state._world_locked:
        return
    head = state._history[-1] if state._history else None
    state.set_clean_baseline(ref={
        "op": head["id"] if head else None,
        "label": f"after {action} to [{head['id'] if head else 'baseline'}]",
    })


def _attach_verification(result, target_objects):
    missing, extra = _verify(target_objects)
    if missing or extra:
        result["verified"] = False
        result["warning"] = (
            f"POST-UNDO MISMATCH (missing={missing}, unexpected={extra}). "
            "Recover from a saved .blend checkpoint if needed."
        )
    else:
        result["verified"] = True
    return result


def _converge_step(op_name, target_snap, max_extra=16):
    """Step extra undo/redo frames if a multi-bpy.ops exec phase pushed internal steps."""
    if target_snap is None:
        return 0
    target_hash = state._hash_snapshot(target_snap)
    extra = 0
    while extra < max_extra:
        cur_hash = state._hash_snapshot(state.capture_geometry_snapshot())
        if cur_hash == target_hash:
            break
        try:
            _step_op(op_name)
        except Exception:
            break
        extra += 1
    return extra


def undo_steps(params):
    steps = int(params.get("steps", 1))
    if steps < 1:
        return {"error": "'steps' must be a positive integer"}
    if steps > len(state._history):
        return {
            "error": (
                f"Cannot undo {steps} step(s) — only {len(state._history)} "
                "in history. Scene left untouched."
            )
        }

    reverted = []
    for _ in range(steps):
        entry = state._history.pop()
        state._redo_stack.append(entry)
        reverted.append(entry["label"])
        _step_op("undo")

    if state._history:
        head = state._history[-1]
        target = head["objects"]
        target_snap = state._snapshots.get(head["id"])
    else:
        target = state._undo_baseline
        target_snap = state._undo_baseline_snap
    extra = _converge_step("undo", target_snap)

    result = {
        "success": True,
        "steps": steps,
        "reverted": reverted,
        "history_remaining": len(state._history),
        "redo_available": len(state._redo_stack),
    }
    if extra:
        result["extra_undo_frames"] = extra
    _rebaseline_after_history("undo")
    return _attach_verification(result, target)


def redo_steps(params):
    steps = int(params.get("steps", 1))
    if steps < 1:
        return {"error": "'steps' must be a positive integer"}
    if steps > len(state._redo_stack):
        return {
            "error": (
                f"Cannot redo {steps} step(s) — only {len(state._redo_stack)} "
                "available. Scene left untouched."
            )
        }

    redone = []
    for _ in range(steps):
        entry = state._redo_stack.pop()
        state._history.append(entry)
        redone.append(entry["label"])
        _step_op("redo")

    if state._history:
        head = state._history[-1]
        target = head["objects"]
        target_snap = state._snapshots.get(head["id"])
    else:
        target = None
        target_snap = None
    extra = _converge_step("redo", target_snap)

    result = {
        "success": True,
        "steps": steps,
        "redone": redone,
        "history_remaining": len(state._history),
        "redo_available": len(state._redo_stack),
    }
    if extra:
        result["extra_redo_frames"] = extra
    _rebaseline_after_history("redo")
    return _attach_verification(result, target)


def undo_to(params):
    target_id = params.get("id")
    idx = next((i for i, h in enumerate(state._history) if h["id"] == target_id), None)
    if idx is None:
        return {"error": f"ID '{target_id}' not found in history"}
    steps = len(state._history) - idx - 1
    if steps <= 0:
        return {"success": True, "steps": 0, "note": f"already at [{target_id}]"}
    return undo_steps({"steps": steps})


def mark_checkpoint(params):
    name = (params.get("name") or "").strip()
    if not name:
        return {"error": "mark requires name=<checkpoint>"}
    head_id = state._history[-1]["id"] if state._history else None
    state._marks[name] = head_id
    return {
        "success": True,
        "mark": name,
        "at": head_id,
        "history_depth": len(state._history),
    }


def restore_checkpoint(params):
    name = (params.get("name") or "").strip()
    if not name:
        return {"error": "restore requires name=<checkpoint>"}
    if name not in state._marks:
        return {"error": f"no checkpoint '{name}'"}
    head_id = state._marks[name]
    if head_id is None:
        steps = len(state._history)
        if steps == 0:
            return {"success": True, "steps": 0, "note": f"already at '{name}' (baseline)"}
        result = undo_steps({"steps": steps})
        result["restored"] = name
        return result
    if not any(h["id"] == head_id for h in state._history):
        return {"error": f"checkpoint '{name}' ({head_id}) is no longer on the live branch"}
    result = undo_to({"id": head_id})
    result["restored"] = name
    return result


def acknowledge_mutation(params=None):
    return state.acknowledge_mutation()


def inspect_changes(params=None):
    params = params or {}
    name = (params.get("name") or "").strip()
    if state._clean_snapshot is None:
        return {
            "success": True,
            "objects": [],
            "since": {},
            "locked": state._world_locked,
            "note": "no baseline yet",
        }
    after = state.capture_geometry_snapshot()
    objs = state.rich_diff(state._clean_snapshot, after, only=name or None)
    return {
        "success": True,
        "since": state._baseline_ref or {},
        "locked": state._world_locked,
        "filter": name,
        "objects": objs,
    }


TOOLS = {
    "get_history": get_history,
    "undo_steps": undo_steps,
    "redo_steps": redo_steps,
    "undo_to": undo_to,
    "mark_checkpoint": mark_checkpoint,
    "restore_checkpoint": restore_checkpoint,
    "acknowledge_mutation": acknowledge_mutation,
    "inspect_changes": inspect_changes,
}
