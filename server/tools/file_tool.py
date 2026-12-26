"""file — save/open/list .blend files, import meshes/.blend, export meshes (compact receipts)."""

from typing import Literal

from server._core import call_blender, mcp
from ._common import tag, unknown

_OPS = ["save", "open", "list", "import", "export"]


@mcp.tool(name="file")
def file_tool(
    op: Literal["save", "open", "list", "import", "export"] = "list",
    name: tag(str, "[save/open] design name in ~/blender-designs or absolute .blend path.") = "",
    path: tag(str, "[import/export/save/open] file path.") = "",
    targets: tag(str, "[export] optional comma-list/collection to export (empty = whole scene).") = "",
    link: tag(bool, "[import] True = library-link instead of append for .blend.") = False,
) -> str:
    """
    Save/open/list `.blend` files and import/export `.glb`, `.gltf`, `.obj`, `.fbx`, `.stl`, `.blend`.
    """
    o = op.lower().strip()
    if o == "save":
        d = call_blender("save_design", {"name": name or path})
        return f"✓ saved → {d['saved']} (packed={d.get('packed')})" if d.get("success") else d.get("error", "save failed")
    if o == "open":
        d = call_blender("open_design", {"name": name or path})
        return f"✓ opened {d['opened']}" if d.get("success") else d.get("error", "open failed")
    if o == "list":
        d = call_blender("list_designs", {})
        files = d.get("designs") or []
        return f"{d.get('dir')}: " + (", ".join(files) if files else "(empty)")
    if o == "import":
        d = call_blender("import_mesh", {"path": path or name, "name": name if path else "", "link": link})
        if not d.get("success"):
            return d.get("error", "import failed")
        return f"✓ imported {len(d.get('imported', []))} object(s) from {d['path']}: {', '.join(d.get('imported', []))}"
    if o == "export":
        d = call_blender("export_mesh", {"path": path or name, "targets": targets or None})
        if not d.get("success"):
            return d.get("error", "export failed")
        return f"✓ exported {len(d.get('exported', []))} object(s) → {d['path']} ({d['bytes']:,} bytes)"
    return unknown("file", "op", op, _OPS)
