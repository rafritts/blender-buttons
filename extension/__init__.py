"""Blender Buttons v2 — phased bpy execution + perception, quality gates, and inspection."""

import sys

import bpy
from bpy.app.handlers import persistent

from . import server, state, ui

_NEEDS_RELOAD = False


@persistent
def _on_load_post(*_args):
    state.reset_history_state()
    if state._running and not bpy.app.timers.is_registered(server.process_queue):
        bpy.app.timers.register(server.process_queue, persistent=True)


def register():
    global server, state, ui, _NEEDS_RELOAD
    if _NEEDS_RELOAD:
        _stale = [m for m in list(sys.modules) if m.startswith(__name__ + ".")]
        if _stale:
            try:
                for _m in _stale:
                    del sys.modules[_m]
                from . import server as _s, state as _st, ui as _ui
                server, state, ui = _s, _st, _ui
            except Exception as _e:
                print(f"[blender_buttons] hot-reload failed: {_e}")
        _NEEDS_RELOAD = False

    for cls in ui.CLASSES:
        bpy.utils.register_class(cls)

    bpy.types.WindowManager.bb_validate_off = bpy.props.BoolProperty(
        name="Validation OFF",
        description="Disable the validate floor scene-wide for this session",
        default=False,
    )
    bpy.types.WindowManager.bb_label = bpy.props.StringProperty(
        name="Label",
        description="Human-friendly name for this Blender instance",
        default="",
    )
    try:
        bpy.types.VIEW3D_MT_edit_mesh_context_menu.append(ui._draw_save_as_handle)
    except Exception:
        pass
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)
    try:
        prefs = bpy.context.preferences.edit
        if prefs.undo_steps < 256:
            prefs.undo_steps = 256
    except Exception:
        pass
    ui.start_server()


def unregister():
    global _NEEDS_RELOAD
    _NEEDS_RELOAD = True
    state._running = False
    if state._server_sock is not None:
        try:
            state._server_sock.close()
        except Exception:
            pass
        state._server_sock = None
    try:
        bpy.types.VIEW3D_MT_edit_mesh_context_menu.remove(ui._draw_save_as_handle)
    except Exception:
        pass
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    if bpy.app.timers.is_registered(server.process_queue):
        bpy.app.timers.unregister(server.process_queue)
    for prop in ("bb_validate_off", "bb_label"):
        if hasattr(bpy.types.WindowManager, prop):
            delattr(bpy.types.WindowManager, prop)
    for cls in reversed(ui.CLASSES):
        bpy.utils.unregister_class(cls)
