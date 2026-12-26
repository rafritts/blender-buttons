"""scene — outliner tree, status, deep object inspection, new, delete, safe visibility."""

from typing import Literal

from server._core import call_blender, fmt_status, mcp
from ._common import tag, unknown

_OPS = ["tree", "status", "inspect", "new", "delete", "visibility"]


def _fmt_inspect(d: dict) -> str:
    if not d.get("success"):
        return d.get("error", "inspect failed")
    tr = d.get("transform") or {}
    vis = d.get("visibility") or {}
    vflags = []
    if vis.get("hide_eye") or vis.get("hide_viewport"):
        vflags.append("V-off")
    if vis.get("hide_render"):
        vflags.append("R-off")
    vstr = f" [{' '.join(vflags)}]" if vflags else ""
    scl_warn = " ⚠ unapplied" if tr.get("unapplied_scale") else ""
    lines = [
        f"inspect {d['name']} [{d['type']}]{vstr}  cols={d.get('collections', [])}"
        + (f"  parent={d['parent']}" if d.get("parent") else ""),
        f"  dims:      {d.get('eval_dims')}  z={d.get('eval_bounds', {}).get('z')}",
        f"  transform: loc={tr.get('location')}  rot={tr.get('rotation_deg')}°  scale={tr.get('scale')}{scl_warn}",
    ]
    mods = d.get("modifiers") or []
    if mods:
        lines.append(f"  modifiers ({len(mods)}):")
        for m in mods:
            state = "" if m.get("show_viewport") else " (vp-off)"
            ng = f" ng='{m['node_group']}'" if m.get("node_group") else ""
            gn_i = f" ({m['gn_instances']:,} inst)" if m.get("gn_instances") else ""
            extra = m.get("gn_inputs") or m.get("params") or {}
            pstr = "  " + ", ".join(f"{k}={v}" for k, v in list(extra.items())[:6]) if extra else ""
            lines.append(f"    • {m['name']} [{m['type']}]{state}{ng}{gn_i}{pstr}")
    mats = d.get("materials") or []
    if mats:
        lines.append(f"  materials ({len(mats)}):")
        for mt in mats:
            if mt.get("name") is None:
                lines.append(f"    • slot {mt['slot']}: (empty)")
                continue
            lnk = "" if mt.get("surface_linked") else " ⚠ UNLINKED SURFACE"
            lines.append(f"    • slot {mt['slot']}: {mt['name']} ({mt.get('node_count', 0)} nodes){lnk}")
            for k, v in (mt.get("bsdf") or {}).items():
                lines.append(f"        {k}: {v}")
    vgs = d.get("vertex_groups") or []
    if vgs:
        parts = [
            f"{vg['name']}({vg['vert_count']}v {vg['weight_range']})" if "vert_count" in vg else vg["name"]
            for vg in vgs[:10]
        ]
        more = f" (+{len(vgs) - 10} more)" if len(vgs) > 10 else ""
        lines.append(f"  vgroups:   {', '.join(parts)}{more}")
    sks = d.get("shape_keys") or []
    if sks:
        parts = [f"{s['name']}={s['value']}" + ("*" if s.get("active") else "") for s in sks[:10]]
        lines.append(f"  shapekeys: {', '.join(parts)}")
    uvs = d.get("uv_layers") or []
    if uvs:
        parts = [u["name"] + ("*" if u.get("active") else "") for u in uvs]
        lines.append(f"  uvs:       {', '.join(parts)}")
    return "\n".join(lines)


@mcp.tool(name="scene")
def scene_tool(
    op: Literal["tree", "status", "inspect", "new", "delete", "visibility"] = "tree",
    filter: tag(str, "[tree] substring filter on object/collection names.") = "",
    type: tag(str, "[tree] object type filter (MESH/CAMERA/LIGHT/CURVE/...).") = "",
    summarize: tag(int, "[tree] collapse collections larger than N (0 disables).") = 25,
    empty: tag(bool, "[new] True clears default cube/camera/light.") = False,
    targets: tag(str, "[inspect/delete/visibility] object or collection name (or comma-list).") = "",
    viewport: tag(bool, "[visibility] True=show, False=hide (collections use layer_collection.exclude).") = None,
    render: tag(bool, "[visibility] True=render, False=hide from render.") = None,
    disable_viewport: tag(bool, "[visibility] force obj.hide_viewport instead of eye icon.") = False,
) -> str:
    """
    Inspect and manage the scene outliner.
      tree       — hierarchy with `[V-off]`/`[R-off]`/`[EXCL]` visibility flags & GN instance counts.
      status     — compact active/dims/render/lock status snapshot.
      inspect    — deep dossier for one object (modifiers+params, shader graph trace, vgroups, shape keys, UVs).
      new        — reset to fresh scene (`empty=True` for blank slate).
      delete     — delete objects or collections by name.
      visibility — GN-safe hide/show (never breaks `Collection Info` by default).
    """
    o = op.lower().strip()
    if o == "tree":
        res = call_blender("get_scene_tree", {"filter": filter, "type": type, "summarize": summarize})
        return res.get("tree", res.get("error", "tree failed"))
    if o == "status":
        res = call_blender("get_blender_status", {})
        if not res.get("success"):
            return res.get("error", "status failed")
        return fmt_status({"blender_status": res["status"]}).lstrip("\n")
    if o == "inspect":
        return _fmt_inspect(call_blender("inspect_object", {"target": targets}))
    if o == "new":
        d = call_blender("new_scene", {"empty": empty})
        return f"✓ reset to {d['reset_to']} (objects={len(d.get('objects', []))})" if d.get("success") else d.get("error", "failed")
    if o == "delete":
        d = call_blender("delete_objects", {"targets": targets})
        if not d.get("success"):
            return d.get("error", "delete failed")
        parts = []
        if d.get("deleted_objects"):
            parts.append("objs=" + ",".join(d["deleted_objects"]))
        if d.get("deleted_collections"):
            parts.append("cols=" + ",".join(d["deleted_collections"]))
        if d.get("missing"):
            parts.append("missing=" + ",".join(d["missing"]))
        return ("✓ deleted " + "  ".join(parts)) + fmt_status(d)
    if o == "visibility":
        d = call_blender(
            "set_visibility",
            {
                "target": targets,
                "viewport": viewport,
                "render": render,
                "disable_viewport": disable_viewport,
            },
        )
        if not d.get("success"):
            return d.get("error", "visibility failed")
        items = ", ".join(f"{c['name']}({c['kind']})" for c in d.get("changed", []))
        return f"✓ visibility updated: {items}" + fmt_status(d)
    return unknown("scene", "op", op, _OPS)
