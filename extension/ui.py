"""Blender UI panels and operators for Blender Buttons 2.0."""

import threading

import bpy

from . import handles, server, state, validation


def start_server():
    if state._running:
        return False
    sock = server.bind_free_port()
    if sock is None:
        return False
    state._running = True
    state._server_thread = threading.Thread(target=server.server_loop, args=(sock,), daemon=True)
    state._server_thread.start()
    if not bpy.app.timers.is_registered(server.process_queue):
        bpy.app.timers.register(server.process_queue, persistent=True)
    return True


class BB_OT_StartServer(bpy.types.Operator):
    bl_idname = "bb.start_server"
    bl_label = "Start Server"

    def execute(self, context):
        if state._running:
            self.report({'INFO'}, f"Already running on port {state.PORT}")
            return {'FINISHED'}
        if not start_server():
            self.report({'ERROR'}, f"No free port in {state.PORT_MIN}-{state.PORT_MAX - 1}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Blender Buttons listening on port {state.PORT}")
        return {'FINISHED'}


class BB_OT_StopServer(bpy.types.Operator):
    bl_idname = "bb.stop_server"
    bl_label = "Stop Server"

    def execute(self, context):
        state._running = False
        if state._server_sock is not None:
            try:
                state._server_sock.close()
            except Exception:
                pass
            state._server_sock = None
        if bpy.app.timers.is_registered(server.process_queue):
            bpy.app.timers.unregister(server.process_queue)
        self.report({'INFO'}, "Server stopped")
        return {'FINISHED'}


class BB_OT_SaveAsHandle(bpy.types.Operator):
    bl_idname = "bb.save_as_handle"
    bl_label = "Save as Handle"
    bl_options = {'REGISTER', 'UNDO'}

    name: bpy.props.StringProperty(name="Handle Name", default="")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and obj.mode == 'EDIT'

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        result = handles.mint_from_active_selection(self.name)
        if not result.get("success"):
            self.report({'ERROR'}, result.get("error", "failed to mint handle"))
            return {'CANCELLED'}
        self.report({'INFO'}, f"Handle '{result['name']}' saved")
        return {'FINISHED'}


class BB_OT_ValidateRevoke(bpy.types.Operator):
    bl_idname = "bb.validate_revoke"
    bl_label = "Revoke"
    a: bpy.props.StringProperty()
    b: bpy.props.StringProperty()
    check: bpy.props.StringProperty(default="clipping")

    def execute(self, context):
        res = validation.revoke_intent(self.a, self.b, self.check)
        if res.get("error"):
            self.report({'ERROR'}, res["error"])
            return {'CANCELLED'}
        self.report({'INFO'}, f"Revoked {self.a}↔{self.b}")
        return {'FINISHED'}


class BB_OT_Acknowledge(bpy.types.Operator):
    bl_idname = "bb.acknowledge"
    bl_label = "Clear World Lock"

    def execute(self, context):
        state.acknowledge_mutation()
        self.report({'INFO'}, "World lock cleared and baseline refreshed")
        return {'FINISHED'}


def _draw_save_as_handle(self, context):
    self.layout.operator(BB_OT_SaveAsHandle.bl_idname, icon='EMPTY_ARROWS')


class BB_PT_Panel(bpy.types.Panel):
    bl_label = "Blender Buttons"
    bl_idname = "BB_PT_panel"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "scene"

    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)
        row.operator("bb.start_server", icon='PLAY')
        row.operator("bb.stop_server", icon='PAUSE')
        layout.label(text=f"Status: {'Running' if state._running else 'Stopped'}  (port {state.PORT})")
        layout.prop(context.window_manager, "bb_label", text="Label")


class BB_PT_Sidebar(bpy.types.Panel):
    bl_label = "Blender Buttons"
    bl_idname = "BB_PT_sidebar"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Blender Buttons"

    def draw(self, context):
        layout = self.layout
        wm = context.window_manager
        row = layout.row(align=True)
        row.operator("bb.start_server", icon='PLAY', text="Start")
        row.operator("bb.stop_server", icon='PAUSE', text="Stop")
        layout.label(text=f"{'Running' if state._running else 'Stopped'} · port {state.PORT}")
        layout.prop(wm, "bb_label", text="Label")

        if state._world_locked:
            box = layout.box()
            box.alert = True
            box.label(text="World locked (external edit)", icon='ERROR')
            box.operator("bb.acknowledge", icon='CHECKMARK')

        box = layout.box()
        box.label(text="Validate Floor", icon='CHECKMARK')
        box.prop(wm, "bb_validate_off", text="Disable globally")
        intents = validation.list_intents()
        if intents:
            for e in intents[:12]:
                r = box.row(align=True)
                r.label(text=f"{e['check']}: {e['a']}↔{e['b']} [{e.get('status', '?')}]")
                op = r.operator("bb.validate_revoke", text="", icon='X')
                op.a = e["a"]
                op.b = e["b"]
                op.check = e["check"]
        else:
            box.label(text="(no declared intents)")


CLASSES = (
    BB_OT_StartServer,
    BB_OT_StopServer,
    BB_OT_SaveAsHandle,
    BB_OT_ValidateRevoke,
    BB_OT_Acknowledge,
    BB_PT_Panel,
    BB_PT_Sidebar,
)
