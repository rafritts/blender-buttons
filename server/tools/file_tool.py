"""file — save/open/list .blend files, import/export meshes (incl. USD), and asset instancing."""

from typing import Literal

from server._core import call_blender, mcp
from ._common import tag, unknown

_OPS = ["save", "open", "list", "import", "import_asset", "place_instance", "export"]


@mcp.tool(name="file")
def file_tool(
    op: Literal["save", "open", "list", "import", "import_asset", "place_instance", "export"] = "list",
    name: tag(str, "[save/open] design name; [import_asset] asset id (default stem); [place_instance] instance name.") = "",
    path: tag(str, "[import/import_asset/export/save/open] file path.") = "",
    targets: tag(str, "[export] optional comma-list/collection to export (empty = whole scene).") = "",
    link: tag(bool, "[import] True = library-link instead of append for .blend.") = False,
    pack: tag(bool, "[save] pack external textures into .blend (set False for huge multi-GB USD texture scenes).") = True,
    proto: tag(str, "[place_instance] prototype name (e.g. 'Proto_chair' or 'chair').") = "",
    collection: tag(str, "[import_asset/place_instance] target collection for the placed instance.") = "",
    normalize: tag(bool, "[import_asset] shift prototype roots so bottom-center is at (0,0,0).") = True,
    place: tag(bool, "[import_asset] place a Collection Instance in the scene after importing.") = True,
    reuse: tag(bool, "[import_asset] reuse existing Proto_<name> if already loaded.") = True,
    loc: tag(str, "[import_asset/place_instance] comma-separated 'x,y,z' world position.") = "0,0,0",
    rot_deg: tag(str, "[import_asset/place_instance] comma-separated 'rx,ry,rz' Euler degrees.") = "0,0,0",
    scale: tag(str, "[import_asset/place_instance] uniform scalar or 'sx,sy,sz'.") = "1",
    timeout: tag(float, "[import/import_asset/export] timeout seconds (heavy USD imports may need 300+).") = 300.0,
) -> str:
    """
    Save/open/list `.blend` files, import/export `.usd`, `.usda`, `.usdc`, `.glb`, `.gltf`,
    `.obj`, `.fbx`, `.stl`, `.blend`, and manage prototype-isolated Collection Instances
    (`import_asset`, `place_instance`).
    """
    o = op.lower().strip()
    if o == "save":
        d = call_blender("save_design", {"name": name or path, "pack": pack}, timeout=timeout)
        return f"✓ saved → {d['saved']} (packed={d.get('packed')})" if d.get("success") else d.get("error", "save failed")
    if o == "open":
        d = call_blender("open_design", {"name": name or path}, timeout=timeout)
        return f"✓ opened {d['opened']}" if d.get("success") else d.get("error", "open failed")
    if o == "list":
        d = call_blender("list_designs", {})
        files = d.get("designs") or []
        return f"{d.get('dir')}: " + (", ".join(files) if files else "(empty)")
    if o == "import":
        d = call_blender("import_mesh", {"path": path or name, "name": name if path else "", "link": link}, timeout=timeout)
        if not d.get("success"):
            return d.get("error", "import failed")
        return f"✓ imported {len(d.get('imported', []))} object(s) from {d['path']}: {', '.join(d.get('imported', []))}"
    if o == "import_asset":
        d = call_blender(
            "import_asset",
            {
                "path": path,
                "name": name,
                "collection": collection,
                "normalize": normalize,
                "place": place,
                "reuse": reuse,
                "loc": loc,
                "rot_deg": rot_deg,
                "scale": scale,
            },
            timeout=timeout,
        )
        if not d.get("success"):
            return d.get("error", "import_asset failed")
        tag_r = " (reused)" if d.get("reused") else " (normalized)" if d.get("normalized") else ""
        inst = f"  instance={d['instance_name']}" if d.get("instance_name") else ""
        return (
            f"✓ asset '{d['asset_name']}' → {d['proto_collection']}{tag_r}{inst}  "
            f"dims={d.get('dims')}  meshes={d.get('mesh_count')}  unique_tris={d.get('unique_tris', 0):,}"
        )
    if o == "place_instance":
        d = call_blender(
            "place_instance",
            {
                "proto": proto or name,
                "name": name if proto else "",
                "collection": collection,
                "loc": loc,
                "rot_deg": rot_deg,
                "scale": scale,
            },
        )
        if not d.get("success"):
            return d.get("error", "place_instance failed")
        return (
            f"✓ instance '{d['instance_name']}' → {d['proto_collection']}  "
            f"loc={d.get('location')}  dims={d.get('dims')}"
        )
    if o == "export":
        d = call_blender("export_mesh", {"path": path or name, "targets": targets or None}, timeout=timeout)
        if not d.get("success"):
            return d.get("error", "export failed")
        return f"✓ exported {len(d.get('exported', []))} object(s) → {d['path']} ({d['bytes']:,} bytes)"
    return unknown("file", "op", op, _OPS)
