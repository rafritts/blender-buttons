"""inspect — turnaround contact sheets (clay / true-quad wireframe / shaded), renders, rig, diagnostics."""

import os
from typing import Literal

from mcp.server.fastmcp import Image

from server._core import call_blender, fmt_status, mcp
from ._common import tag, unknown

_OPS = [
    "turnaround", "calibrate", "render", "rig", "check_framing", "check_focus", "check_exposure",
    "check_visible", "render_settings", "shading", "angle", "orbit",
    "active_camera", "camera_lens", "camera_dof",
]


def _fmt_framing(res: dict) -> str:
    if not res.get("success"):
        return res.get("error", "check_framing failed")
    ref = res.get("frame_ref") or {}
    lines = [f"framing ({res.get('camera')}, {ref.get('resolution')} {ref.get('aspect')}):"]
    for f in res.get("framing", []):
        clip = f"  CLIPPED {f['clipped']}" if f.get("clipped") else ""
        behind = "  BEHIND_CAMERA" if f.get("behind_camera") else ""
        lines.append(
            f"  {f['object']}: {f['frame_pct'][0]}%×{f['frame_pct'][1]}%  "
            f"visible={f.get('visible_surface_pct', '?')}%{clip}{behind}"
        )
    return "\n".join(lines)


def _fmt_focus(res: dict) -> str:
    if not res.get("success"):
        return res.get("error", "check_focus failed")
    slab = "∞" if res.get("dof_far_m") is None else f"{res.get('dof_slab_mm')}mm"
    lines = [
        f"focus ({res.get('camera')}, {res.get('lens_mm')}mm f/{res.get('aperture_fstop')}, "
        f"focus={res.get('focus_distance_m')}m, dof={res.get('use_dof')}, slab={slab}):"
    ]
    for t in res.get("targets", []):
        mark = "SHARP" if t.get("in_focus") else f"SOFT({t.get('in_focus_pct')}%)"
        lines.append(f"  {t['object']}: {mark}  depth={t.get('depth_mm')}mm  px={t.get('frame_px')}")
    if res.get("resolved_aperture") is not None:
        lines.append(f"  suggested aperture for {res.get('resolve_for')}: f/{res['resolved_aperture']}")
    return "\n".join(lines)


def _fmt_exposure(res: dict) -> str:
    if not res.get("success"):
        return res.get("error", "check_exposure failed")
    lines = [f"exposure (key:fill={res.get('key_fill_ratio', '?')}):"]
    for t in res.get("targets", res.get("exposure", [])):
        if isinstance(t, dict):
            lines.append(
                f"  {t.get('object', '?')}: {t.get('stops', '?')} stops  "
                f"verdict={t.get('verdict', '?')}  shadow={t.get('shadow_pct', '?')}%"
            )
    if res.get("suggested_energy") is not None:
        lines.append(f"  suggested energy for {res.get('resolve_for')}: {res['suggested_energy']}")
    return "\n".join(lines)


def _fmt_visible(res: dict) -> str:
    if not res.get("success"):
        return res.get("error", "check_visible failed")
    lines = [f"visibility from {res.get('camera')}:"]
    for v in res.get("visibility", []):
        tag_s = "VISIBLE" if v.get("visible") else "HIDDEN"
        lines.append(f"  {v['object']}: {tag_s} ({v.get('visible_surface_pct')}% front-facing clear)")
    return "\n".join(lines)


def _fmt_settings(res: dict) -> str:
    if not res.get("success"):
        return res.get("error", "render_settings failed")
    c = res.get("color") or {}
    lines = [
        f"render: {res.get('engine')}  {res.get('resolution')}  {res.get('format')}  "
        f"avail={res.get('available_engines')}",
        f"  color:  {c.get('view_transform')} / {c.get('look')}  exp={c.get('exposure')}  gamma={c.get('gamma')}",
    ]
    if "cycles" in res:
        cy = res["cycles"]
        gpus = (cy.get("compute") or {}).get("gpu_devices_enabled") or []
        lines.append(f"  cycles: samples={cy.get('samples')}  device={cy.get('device')}  denoise={cy.get('use_denoising')}  gpus={gpus}")
    elif "eevee" in res:
        ev = res["eevee"]
        lines.append(f"  eevee:  samples={ev.get('samples')}  raytracing={ev.get('raytracing')}")
    return "\n".join(lines)


@mcp.tool(name="inspect")
def inspect_tool(
    op: Literal[
        "turnaround", "calibrate", "render", "rig", "check_framing", "check_focus", "check_exposure",
        "check_visible", "render_settings", "shading", "angle", "orbit",
        "active_camera", "camera_lens", "camera_dof",
    ] = "turnaround",
    style: tag(str, "[turnaround/render] clay | wireframe | shaded.") = "clay",
    wireframe_basis: tag(str, "[turnaround/render wireframe] cage (default, pre-Subsurf control loops) | evaluated.") = "cage",
    preset: tag(str, "[turnaround] standard (Front/3-4/Side/Back) | ortho (Front/Side/Top/3-4).") = "standard",
    targets: tag(str, "[turnaround/check_*] comma-list or collection (empty = visible meshes).") = "",
    filepath: tag(str, "[turnaround/render] output PNG path (optional; auto-generated if empty).") = "",
    tile_size: tag(int, "[turnaround] per-tile pixel resolution (default 512 -> 1028x1028 sheet).") = 512,
    resolution_x: tag(int, "[render] width in px.") = None,
    resolution_y: tag(int, "[render] height in px.") = None,
    samples: tag(int, "[turnaround/render] sample count.") = None,
    engine: tag(str, "[turnaround/render] CYCLES | BLENDER_EEVEE (optional).") = "",
    lens: tag(float, "[turnaround/camera_lens] focal length in mm.") = None,
    fill: tag(float, "[turnaround/rig] target frame fill fraction (default 0.74).") = 0.74,
    transparent: tag(bool, "[render] transparent film alpha.") = None,
    texture_limit: tag(str, "[turnaround/calibrate/render] optional Cycles texture_limit_render (e.g. '2048').") = "",
    return_image: tag(bool, "[turnaround/calibrate/render] return MCP Image content inline alongside summary text.") = True,
    # rig / orbit / camera
    rig: tag(str, "[rig] camera or light object to position+aim.") = "",
    subject: tag(str, "[rig] object(s) or collection to frame/aim at.") = "",
    azimuth: tag(float, "[rig/orbit] horizontal angle deg (0=front -Y, 90=+X right).") = 35.0,
    elevation: tag(float, "[rig/orbit] vertical angle deg above horizon.") = 24.0,
    distance: tag(float, "[rig/orbit] distance in m.") = 2.0,
    fit: tag(bool, "[rig] exact FOV-based distance fit to frame subject cleanly.") = False,
    auto_frame: tag(bool, "[orbit] auto-derive distance from bounds.") = False,
    camera: tag(str, "[render/check_*/active_camera/camera_lens/camera_dof] camera name.") = "",
    focus_object: tag(str, "[camera_dof/check_focus] target object name.") = "",
    focus_distance: tag(float, "[camera_dof/check_focus] distance in m.") = None,
    aperture: tag(float, "[camera_dof/check_focus] f-stop.") = None,
    resolve_for: tag(str, "[check_focus/check_exposure] object or light to solve for.") = "",
    # viewport
    mode: tag(str, "[shading] WIREFRAME | SOLID | MATERIAL | RENDERED.") = "MATERIAL",
    angle: tag(str, "[angle] FRONT|BACK|LEFT|RIGHT|TOP|BOTTOM|CAMERA.") = "FRONT",
):
    """
    Visual checkpointing and camera/lighting inspection.

      turnaround — 2×2 contact sheet in `clay` (silhouette), `wireframe` (TRUE quad
                   edge flow via Geometry Nodes; `wireframe_basis=cage` shows control
                   loops pre-Subsurf, `evaluated` shows final), or `shaded`.
      calibrate  — isolated orientation & scale contact sheet (+X red, +Y green axis
                   bars) for up to 12 objects, Collection Instances, or `Proto_*` collections.
      render     — single hero render from active or named camera.
      rig        — position+aim a camera or light around `subject`; `fit=True` uses exact FOV math.
      check_framing / check_focus / check_exposure / check_visible / render_settings
      shading / angle / orbit / active_camera / camera_lens / camera_dof
    """
    o = op.lower().strip()
    if o == "turnaround":
        p = {
            "style": style,
            "wireframe_basis": wireframe_basis,
            "preset": preset,
            "tile_size": tile_size,
            "fill": fill,
        }
        if targets:
            p["targets"] = targets
        if filepath:
            p["filepath"] = filepath
        if samples is not None:
            p["samples"] = samples
        if engine:
            p["engine"] = engine
        if lens is not None:
            p["lens"] = lens
        if texture_limit:
            p["texture_limit"] = texture_limit
        res = call_blender("turnaround_sheet", p, timeout=180.0)
        if not res.get("success"):
            return res.get("error", "turnaround failed")
        wb = f" ({res['wireframe_basis']})" if res.get("wireframe_basis") else ""
        skip = f"  skipped_wire={res['skipped_wireframe']}" if res.get("skipped_wireframe") else ""
        summary = (
            f"✓ turnaround {res['style']}{wb} [{res['preset']}] "
            f"{res['resolution'][0]}×{res['resolution'][1]} ({res['engine']}, {res['samples']}spp) "
            f"→ {res['filepath']} ({res['bytes']:,} bytes){skip}"
        )
        if return_image and os.path.isfile(res["filepath"]):
            return [summary, Image(path=res["filepath"])]
        return summary
    if o == "calibrate":
        p = {"tile_size": tile_size}
        if targets:
            p["targets"] = targets
        if filepath:
            p["filepath"] = filepath
        if samples is not None:
            p["samples"] = samples
        if engine:
            p["engine"] = engine
        if texture_limit:
            p["texture_limit"] = texture_limit
        res = call_blender("calibrate_assets", p, timeout=240.0)
        if not res.get("success"):
            return res.get("error", "calibrate failed")
        dims_lines = [
            f"  • {a['name']} [{a['type']}]: {a['dims']}"
            for a in (res.get("assets") or [])
        ]
        summary = (
            f"✓ calibrate {res['count']} asset(s) "
            f"{res['resolution'][0]}×{res['resolution'][1]} → {res['filepath']} ({res['bytes']:,} bytes)\n"
            + "\n".join(dims_lines)
        )
        if return_image and os.path.isfile(res["filepath"]):
            return [summary, Image(path=res["filepath"])]
        return summary
    if o == "render":
        p = {"style": style, "wireframe_basis": wireframe_basis}
        if filepath:
            p["filepath"] = filepath
        if camera:
            p["camera"] = camera
        if resolution_x is not None:
            p["resolution_x"] = resolution_x
        if resolution_y is not None:
            p["resolution_y"] = resolution_y
        if samples is not None:
            p["samples"] = samples
        if engine:
            p["engine"] = engine
        if transparent is not None:
            p["transparent"] = transparent
        if texture_limit:
            p["texture_limit"] = texture_limit
        res = call_blender("render_to_file", p, timeout=180.0)
        if not res.get("success"):
            return res.get("error", "render failed")
        wb = f" ({res['wireframe_basis']})" if res.get("wireframe_basis") else ""
        summary = (
            f"✓ render {res['style']}{wb} {res['resolution'][0]}×{res['resolution'][1]} "
            f"({res['engine']}, cam={res['camera']}) → {res['filepath']} ({res['bytes']:,} bytes)"
        )
        if return_image and os.path.isfile(res["filepath"]):
            return [summary, Image(path=res["filepath"])]
        return summary
    if o == "rig":
        res = call_blender(
            "rig_around",
            {
                "rig": rig or camera,
                "subject": subject,
                "azimuth": azimuth,
                "elevation": elevation,
                "distance": distance,
                "fit": fit,
                "fill": fill,
            },
        )
        if not res.get("success"):
            return res.get("error", "rig failed")
        fn = f"  ({res['focus_note']})" if res.get("focus_note") else ""
        return (
            f"✓ rigged {res['rigged']} → {res['subject']}  "
            f"az={res['azimuth']}° el={res['elevation']}° d={res['distance']}m "
            f"fit={res['fit']}{fn}"
        ) + fmt_status(res)
    if o == "check_framing":
        return _fmt_framing(call_blender("check_framing", {"targets": targets or None, "camera": camera or None}))
    if o == "check_focus":
        p = {"targets": targets or None, "camera": camera or None}
        if aperture is not None:
            p["aperture"] = aperture
        if focus_distance is not None:
            p["focus_distance"] = focus_distance
        if focus_object:
            p["focus_object"] = focus_object
        if resolve_for:
            p["resolve_for"] = resolve_for
        return _fmt_focus(call_blender("check_focus", p))
    if o == "check_exposure":
        return _fmt_exposure(call_blender("check_exposure", {"targets": targets or None, "resolve_for": resolve_for or None}))
    if o == "check_visible":
        return _fmt_visible(call_blender("check_visible", {"targets": targets or None, "camera": camera or None}))
    if o == "render_settings":
        return _fmt_settings(call_blender("render_settings", {}))
    if o == "shading":
        res = call_blender("set_viewport_shading", {"mode": mode})
        return f"✓ viewport shading → {res['mode']}" if res.get("success") else res.get("error", "failed")
    if o == "angle":
        res = call_blender("set_viewport_angle", {"angle": angle})
        return f"✓ viewport angle → {res['angle']}" if res.get("success") else res.get("error", "failed")
    if o == "orbit":
        res = call_blender("orbit_viewport", {
            "azimuth": azimuth, "elevation": elevation, "distance": distance,
            "target": subject or targets, "auto_frame": auto_frame,
        })
        return (
            f"✓ viewport orbit az={res['azimuth']}° el={res['elevation']}° d={res['distance']}m"
            if res.get("success") else res.get("error", "failed")
        )
    if o == "active_camera":
        res = call_blender("set_active_camera", {"camera": camera or subject})
        return f"✓ active camera → {res['camera']}" if res.get("success") else res.get("error", "failed")
    if o == "camera_lens":
        res = call_blender("set_camera_lens", {"camera": camera or None, "lens": lens})
        return f"✓ {res['camera']} lens → {res['lens']}mm" if res.get("success") else res.get("error", "failed")
    if o == "camera_dof":
        p = {"camera": camera or None}
        if focus_object:
            p["focus_object"] = focus_object
        if focus_distance is not None:
            p["focus_distance"] = focus_distance
        if aperture is not None:
            p["aperture"] = aperture
        res = call_blender("set_camera_dof", p)
        return (
            f"✓ {res['camera']} DOF: dist={res['focus_distance']}m f/{res['aperture_fstop']}"
            + (f" target={res['focus_object']}" if res.get("focus_object") else "")
            if res.get("success") else res.get("error", "failed")
        )
    return unknown("inspect", "op", op, _OPS)
