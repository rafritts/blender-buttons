"""history — undo/redo, checkpoints, diff, external changes, and SPEC-15 acknowledge (compact receipts)."""

from typing import Literal

from server._core import call_blender, mcp
from ._common import tag, unknown

_OPS = ["list", "undo", "redo", "undo_to", "mark", "restore", "diff", "changes", "acknowledge"]


@mcp.tool(name="history")
def history_tool(
    op: Literal["list", "undo", "redo", "undo_to", "mark", "restore", "diff", "changes", "acknowledge"] = "list",
    steps: tag(int, "[undo/redo] number of steps.") = 1,
    id: tag(str, "[undo_to/diff] history op_id.") = "",
    name: tag(str, "[mark/restore] checkpoint name; [changes] optional object substring filter.") = "",
) -> str:
    """
    Transactional history, checkpoints, and external-mutation interlock.
    """
    o = op.lower().strip()
    if o == "list":
        d = call_blender("get_history", {})
        hist = d.get("history") or []
        if not hist:
            return f"history: empty (redo={d.get('redo_available', 0)})"
        lines = [f"history ({len(hist)} steps, redo={d.get('redo_available', 0)}):"]
        for h in hist[-20:]:
            lines.append(f"  [{h['id']}] {h['label']}")
        return "\n".join(lines)
    if o == "undo":
        d = call_blender("undo_steps", {"steps": steps})
        if not d.get("success"):
            return d.get("error", "undo failed")
        v = "verified" if d.get("verified") else f"⚠ {d.get('warning', 'mismatch')}"
        return f"✓ undo {d['steps']} ({', '.join(d['reverted'])})  remaining={d['history_remaining']}  redo={d['redo_available']}  [{v}]"
    if o == "redo":
        d = call_blender("redo_steps", {"steps": steps})
        if not d.get("success"):
            return d.get("error", "redo failed")
        v = "verified" if d.get("verified") else f"⚠ {d.get('warning', 'mismatch')}"
        return f"✓ redo {d['steps']} ({', '.join(d['redone'])})  remaining={d['history_remaining']}  redo={d['redo_available']}  [{v}]"
    if o == "undo_to":
        d = call_blender("undo_to", {"id": id})
        return f"✓ undo_to {id} ({d.get('steps', 0)} steps)" if d.get("success") else d.get("error", "failed")
    if o == "mark":
        d = call_blender("mark_checkpoint", {"name": name})
        return f"✓ marked '{d['mark']}' at [{d.get('at') or 'baseline'}]" if d.get("success") else d.get("error", "failed")
    if o == "restore":
        d = call_blender("restore_checkpoint", {"name": name})
        return f"✓ restored '{name}' ({d.get('steps', 0)} steps)" if d.get("success") else d.get("error", "failed")
    if o == "diff":
        d = call_blender("diff_since", {"since": id or "last"})
        if not d.get("success"):
            return d.get("error", "diff failed")
        lines = [f"diff since {d.get('checkpoint')}: +{len(d.get('added', []))} -{len(d.get('deleted', []))} ~{len(d.get('changed', []))}"]
        if d.get("added"):
            lines.append("  added: " + ", ".join(d["added"]))
        if d.get("deleted"):
            lines.append("  deleted: " + ", ".join(d["deleted"]))
        for c in d.get("changed", [])[:12]:
            lines.append(f"  ~ {c['object']}: {c.get('changes')}")
        return "\n".join(lines)
    if o == "changes":
        d = call_blender("inspect_changes", {"name": name})
        objs = d.get("objects") or []
        if not objs:
            return f"changes: none (locked={d.get('locked')})"
        lines = [f"changes (locked={d.get('locked')}, {len(objs)} objects):"]
        for c in objs[:20]:
            lines.append(f"  [{c['status']}] {c['object']}" + (f": {c['changes']}" if c.get("changes") else ""))
        return "\n".join(lines)
    if o == "acknowledge":
        d = call_blender("acknowledge_mutation", {})
        if not d.get("success"):
            return d.get("error", "acknowledge failed")
        return "✓ acknowledged external changes — world lock cleared" if d.get("acknowledged") else "✓ world was already clean — baseline refreshed"
    return unknown("history", "op", op, _OPS)
