"""look — salience-ranked landmark LOD windows (compact receipts)."""

from typing import Literal

from server._core import call_blender, mcp
from ._common import pretty, tag, unknown

_OPS = ["open", "at", "up", "status", "reset"]


def _fmt_look(d: dict) -> str:
    if not d.get("success"):
        return d.get("error", pretty(d))
    if d.get("reset"):
        return "✓ look window stack reset"
    w = d.get("window") or d
    hdr = w.get("object") or w.get("label") or "window"
    win_id = w.get("id") or ""
    size = w.get("size")
    size_str = f" size={size}" if size else ""
    lines = [
        f"look {hdr}" + (f" [{win_id}]" if win_id else "")
        + f" ({w.get('n_verts', '?')}v/{w.get('n_faces', '?')}f, "
        + f"{w.get('shells_in_window', '?')} shell(s){size_str}, moved={d.get('moved', '?')})"
    ]
    for lm in (w.get("landmarks") or [])[:12]:
        lines.append(
            f"  • {lm.get('id', '?')}: {lm.get('channel', lm.get('kind', '?'))} "
            f"@ {lm.get('token', '?')} ({lm.get('n_faces', lm.get('faces', '?'))}f, {lm.get('extent', '?')})"
        )
    cands = w.get("candidates") or []
    if cands:
        lines.append(
            f"  candidates ({len(cands)}): "
            + ", ".join(f"{c.get('id')}({c.get('kind')})" for c in cands[:10])
        )
    if w.get("tail"):
        lines.append(f"  tail: {w['tail']}")
    return "\n".join(lines)


@mcp.tool(name="look")
def look_tool(
    op: Literal["open", "at", "up", "status", "reset"] = "open",
    target: tag(str, "[open] mesh object to inspect (empty = active).") = "",
    at: tag(str, "[at] landmark id or position token to descend into.") = "",
    view: tag(str, "[open/at] optional camera/view hint.") = "",
) -> str:
    """
    Explore unfamiliar or imported meshes via recursive salience landmark windows.
    """
    o = op.lower().strip()
    if o == "open":
        return _fmt_look(call_blender("look_window", {"target": target, "view": view}))
    if o == "at":
        return _fmt_look(call_blender("look_window", {"at": at, "view": view}))
    if o == "up":
        return _fmt_look(call_blender("look_window", {"up": True}))
    if o == "status":
        return _fmt_look(call_blender("look_window", {"status": True}))
    if o == "reset":
        return _fmt_look(call_blender("look_window", {"reset": True}))
    return unknown("look", "op", op, _OPS)
