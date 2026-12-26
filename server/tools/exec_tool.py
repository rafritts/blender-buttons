"""exec — primary phased Python/bpy authoring tool for Blender Buttons v2."""

from server._core import call_blender, mcp
from ._common import tag


def _format_receipt(res: dict) -> str:
    if not res.get("success"):
        lines = [f"✗ exec FAILED ({res.get('duration_s', '?')}s): {res.get('error', 'unknown error')}"]
        if res.get("rolled_back"):
            lines.append(f"  rolled_back: True ({res.get('rollback_reason')}, {res.get('rollback_steps', 1)} step(s))")
        if res.get("traceback"):
            lines.append("  traceback:\n" + "\n".join("    " + ln for ln in res["traceback"].splitlines()))
        if res.get("stdout"):
            lines.append("  stdout:\n" + res["stdout"])
        v = res.get("validate")
        if isinstance(v, dict) and v.get("line"):
            lines.append("  " + v["line"])
        if res.get("quality_summary"):
            lines.append("  " + res["quality_summary"])
        return "\n".join(lines)

    head = "✓ exec (dry_run, rolled back)" if res.get("dry_run") else "✓ exec"
    op_tag = f" [{res['op_id']}]" if res.get("op_id") else ""
    lines = [f"{head}{op_tag} {res.get('label', '')} ({res.get('duration_s', '?')}s)"]
    if res.get("created"):
        lines.append(f"  created:     {', '.join(res['created'])}")
    if res.get("touched"):
        lines.append(f"  touched:     {', '.join(res['touched'])}")
    if res.get("deleted"):
        lines.append(f"  deleted:     {', '.join(res['deleted'])}")
    if res.get("new_materials"):
        lines.append(f"  materials+:  {', '.join(res['new_materials'])}")
    if res.get("new_collections"):
        lines.append(f"  collections+:{', '.join(res['new_collections'])}")
    v = res.get("validate")
    if isinstance(v, dict) and v.get("line"):
        mark = "  " if v.get("passed") else "  ⚠ "
        lines.append(mark + v["line"])
    if res.get("quality_summary"):
        lines.append("  " + res["quality_summary"])
    if res.get("stdout"):
        lines.append("  stdout:\n" + "\n".join("    " + ln for ln in res["stdout"].splitlines()))
    return "\n".join(lines)


@mcp.tool(name="exec")
def exec_tool(
    code: tag(str, "Inline Python/bpy script to run with __name__ == '__main__'.") = "",
    path: tag(str, "Path to a .py script file to execute with __name__ == '__main__' and __file__ set.") = "",
    label: tag(str, "Short label for this phase (recorded in history and undo stack).") = "",
    dry_run: tag(bool, "Execute, diff, and validate, then roll back all changes cleanly.") = False,
    strict: tag(bool, "Roll back automatically if scoped validation fails.") = False,
    validate: tag(bool, "Run scoped validate + topology quality check on created/touched meshes.") = True,
    timeout: tag(float, "Timeout in seconds for long scripts.") = 120.0,
) -> str:
    """
    Execute a Python/`bpy` build phase in Blender.

    Runs with `__name__ == "__main__"` and injects `bpy`, `bmesh`, `mathutils`,
    `math`, `random`, and `bb` helpers (`bb.bbox`/`bb.eval_bbox` -> 6-tuple
    `(xmin, ymin, zmin, xmax, ymax, zmax)`, `bb.rest_on`, `bb.snap_to_surface`,
    `bb.snap_flush`, `bb.selection`, `bb.import_asset`, `bb.place_instance`,
    `bb.vram_audit`, `bb.dedup_images`, `bb.hide_collection`, `bb.ensure_material`,
    `bb.socket`, `bb.set_cycles_gpu`, `bb.feel`, `bb.validate`, `bb.quality`,
    `bb.handle`, `bb.handles`, `bb.expect`).

    Returns a ground-truth receipt: created/touched/deleted objects (works on raw
    `bpy`, `bmesh`, and `runpy`), new materials/collections, stdout, scoped
    `validate` result, and anti-triangle-soup `quality` summary. Commits as ONE
    undo step and automatically syncs the external-mutation baseline.
    """
    params = {
        "label": label,
        "dry_run": dry_run,
        "strict": strict,
        "validate": validate,
    }
    if code:
        params["code"] = code
    if path:
        params["path"] = path
    res = call_blender("exec_script", params, label=label, timeout=timeout)
    return _format_receipt(res)
