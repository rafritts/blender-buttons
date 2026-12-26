"""scene — outliner tree, status, selection raycasts, flush snap, VRAM/dedup, inspect, new, delete, visibility."""

from typing import Literal

from server._core import call_blender, fmt_status, mcp
from ._common import tag, unknown

_OPS = ["tree", "status", "selection", "snap", "vram", "dedup_images", "inspect", "new", "delete", "visibility"]


def _fmt_selection(d: dict) -> str:
    if not d.get("success"):
        return d.get("error", "selection failed")
    sel = d.get("selected") or []
    if not sel:
        return "(nothing selected in viewport)"
    lines = [f"selection ({d.get('count', len(sel))} object(s), active={d.get('active')}):"]
    for it in sel:
        act = " ● active" if it.get("active") else ""
        inst = f" [INST→{it['instance_collection']}]" if it.get("instance_collection") else ""
        lines.append(f"  {it['name']} [{it['type']}]{inst}{act}  cols={it.get('collections', [])}")
        lines.append(f"    dims={it.get('dims')}  loc={it.get('location')}  rot={it.get('rotation_deg')}°")
        nb = it.get("nearby_surfaces") or {}
        if nb:
            parts = [f"{k}: {v['hit']} ({v['gap_mm']}mm)" for k, v in nb.items()]
            lines.append("    nearby: " + " · ".join(parts))
    return "\n".join(lines)


def _fmt_snap(d: dict) -> str:
    if not d.get("success"):
        return d.get("error", "snap failed")
    lines = [f"✓ snapped {len(d.get('snapped', []))} object(s):"]
    for s in d.get("snapped", []):
        lines.append(
            f"  {s['object']} ({s['direction']}): shifted {s['shift_mm']}mm → {s['after']}  "
            f"hit={s.get('hit_object')}  gap={s.get('verified_gap_mm')}mm"
        )
    for err in d.get("errors") or []:
        lines.append(f"  ⚠ {err}")
    return "\n".join(lines) + fmt_status(d)


def _fmt_vram(d: dict) -> str:
    if not d.get("success"):
        return d.get("error", "vram failed")
    lines = [
        f"vram: {d.get('image_count')} images ({d.get('duplicate_images')} dupes, {d.get('duplicate_disk_mb')} MB on disk)  "
        f"raw_rgba≈{d.get('est_raw_vram_gb')} GB  unique_tris={d.get('unique_tris', 0):,}  "
        f"tex_limit={d.get('texture_limit_render')}"
    ]
    for it in (d.get("top_largest") or [])[:5]:
        lines.append(f"  • {it['name']}  {it['res']}  ({it['rgba_mb']} MB)")
    if d.get("warning"):
        lines.append(f"  ⚠ {d['warning']}")
    return "\n".join(lines)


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
    inst_str = f" [INST→{d['instance_collection']}]" if d.get("instance_collection") else ""
    scl_warn = " ⚠ unapplied" if tr.get("unapplied_scale") else ""
    lines = [
        f"inspect {d['name']} [{d['type']}]{inst_str}{vstr}  cols={d.get('collections', [])}"
        + (f"  parent={d['parent']}" if d.get("parent") else ""),
        f"  dims:      {d.get('eval_dims')}  z={d.get('eval_bounds', {}).get('z')}",
        f"  transform: loc={tr.get('location')}  rot={tr.get('rotation_deg')}°  scale={tr.get('scale')}{scl_warn}",
    ]
    if d.get("instance_collection"):
        lines.append(f"  instanced: {d.get('instanced_mesh_count', 0)} meshes  {d.get('instanced_unique_tris', 0):,} unique tris")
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
    op: Literal["tree", "status", "selection", "snap", "vram", "dedup_images", "inspect", "new", "delete", "visibility"] = "tree",
    filter: tag(str, "[tree] substring filter on object/collection names.") = "",
    type: tag(str, "[tree] object type filter (MESH/CAMERA/LIGHT/CURVE/...).") = "",
    summarize: tag(int, "[tree] collapse collections larger than N (0 disables).") = 25,
    empty: tag(bool, "[new] True clears default cube/camera/light.") = False,
    targets: tag(str, "[inspect/delete/visibility/snap] object or collection name (empty on snap = current selection).") = "",
    direction: tag(str, "[snap] auto | +X | -X | +Y | -Y | +Z | -Z.") = "auto",
    offset: tag(float, "[snap] gap offset in meters (default 0.002 for walls, 0.0 for -Z).") = None,
    grid: tag(int, "[snap] multi-point raycast grid resolution (default 3 -> 3×3).") = 3,
    viewport: tag(bool, "[visibility] True=show, False=hide (collections use layer_collection.exclude).") = None,
    render: tag(bool, "[visibility] True=render, False=hide from render.") = None,
    disable_viewport: tag(bool, "[visibility] force obj.hide_viewport instead of eye icon.") = False,
) -> str:
    """
    Inspect and manage the scene outliner & live viewport selection.
      tree         — hierarchy with `[V-off]`/`[R-off]`/`[EXCL]`/`[INST→...]` flags & GN instance counts.
      status       — compact active/dims/render/lock status snapshot.
      selection    — live viewport selection with instance-aware dims & 6-way cardinal surface gaps.
      snap         — multi-point raycast flush snap (defaults to selected objects; avoids proud trim clipping).
      vram         — texture VRAM estimate, duplicate images, unique tris, Cycles texture limit.
      dedup_images — deduplicate identical file-backed image datablocks & remap shader nodes.
      inspect      — deep dossier for one object (modifiers+params, shader graph trace, instanced stats).
      new          — reset to fresh scene (`empty=True` for blank slate).
      delete       — delete objects or collections by name.
      visibility   — GN-safe hide/show (never breaks `Collection Info` by default).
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
    if o == "selection":
        return _fmt_selection(call_blender("get_selection", {}))
    if o == "snap":
        p = {"targets": targets or None, "direction": direction, "grid": grid}
        if offset is not None:
            p["offset"] = offset
        return _fmt_snap(call_blender("snap_flush", p))
    if o == "vram":
        return _fmt_vram(call_blender("vram_audit", {}))
    if o == "dedup_images":
        d = call_blender("dedup_images", {}, timeout=120.0)
        if not d.get("success"):
            return d.get("error", "dedup_images failed")
        return (
            f"✓ dedup_images: {d['before']} → {d['after']} images "
            f"(removed {d['removed']}, remapped {d['remapped_nodes']} nodes, "
            f"saved {d['saved_disk_mb']} MB on disk, raw_rgba≈{d['est_raw_vram_gb']} GB)"
        ) + fmt_status(d)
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
