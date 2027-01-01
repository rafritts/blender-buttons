"""Real end-to-end TCP/MCP wire test for Blender Buttons 2.0.

Spawns headless Flatpak Blender running the real socket server + main-thread queue
pump on an ephemeral port (8780..8784), then drives ALL 9 MCP tools through
`server.main.mcp.call_tool(...)` over real TCP sockets.

Usage:
  .venv/bin/python tests/test_mcp_wire.py
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mcp.types import ImageContent, TextContent  # noqa: E402
from server import _core  # noqa: E402
from server.main import mcp  # noqa: E402

OUT_DIR = os.path.join(tempfile.gettempdir(), "bb_wire_test")
os.makedirs(OUT_DIR, exist_ok=True)
_BLENDER_IS_WIN = False


def _to_blender_path(linux_path):
    if _BLENDER_IS_WIN:
        return subprocess.check_output(["wslpath", "-w", linux_path], text=True).strip()
    return linux_path

_BLENDER_BOOT = f"""
import sys, threading, time
sys.path.insert(0, {ROOT!r})
import bpy
from extension import server as bb_server, state

# Bind an upper port in the discovery range so we never collide with a user desktop Blender on 8765.
state.PORT_MIN = 8780
state.PORT_MAX = 8785
sock = bb_server.bind_free_port()
assert sock is not None, 'no free test port in 8780..8784'
state._running = True
bpy.types.WindowManager.bb_label = bpy.props.StringProperty(default='')
bpy.context.window_manager.bb_label = 'wire-test'
t = threading.Thread(target=bb_server.server_loop, args=(sock,), daemon=True)
t.start()
print(f'WIRE_READY port={{state.PORT}}', flush=True)
try:
    while state._running:
        bb_server.process_queue()
        time.sleep(0.02)
except KeyboardInterrupt:
    pass
"""

passed = 0
failures = []


def check(label, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"  ok    {label}")
    else:
        failures.append((label, detail))
        print(f"  FAIL  {label}  ::  {detail}")


async def call(tool, **args):
    result = await mcp.call_tool(tool, args)
    # FastMCP may return a tuple (blocks, meta) or list of content blocks depending on version.
    if isinstance(result, tuple):
        blocks = result[0]
    elif isinstance(result, list):
        blocks = result
    else:
        blocks = [result]
    return blocks


def text_of(blocks):
    return "\n".join(b.text for b in blocks if isinstance(b, TextContent))


async def run_wire_suite(port):
    print("== connect ==")
    b = await call("connect", op="list")
    check("connect list sees wire-test", "wire-test" in text_of(b), text_of(b))
    b = await call("connect", op="attach", port=port)
    check("connect attach succeeds", f"port {port}" in text_of(b), text_of(b))

    print("== scene new + exec + undo/redo ==")
    b = await call("scene", op="new", empty=True)
    check("scene new empty ok", "empty scene" in text_of(b), text_of(b))

    b = await call(
        "exec",
        label="wire phase 1",
        code="""
bpy.ops.mesh.primitive_cube_add(size=0.3, location=(0, 0, 0.15))
cube = bpy.context.active_object
cube.name = 'WireCube'
m = cube.modifiers.new('Subsurf', 'SUBSURF')
m.levels = 2
m.render_levels = 2
mat, _, _, _ = bb.ensure_material('WireMat', base_color=(0.7, 0.4, 0.3), roughness=0.35)
cube.data.materials.append(mat)
print('WIRE_EXEC_OK')
""",
    )
    txt = text_of(b)
    check("exec succeeded over TCP", "✓ exec" in txt and "WireCube" in txt and "WIRE_EXEC_OK" in txt, txt)

    b = await call("exec", label="wire dry run", dry_run=True, code="bpy.ops.mesh.primitive_ico_sphere_add(radius=0.2); bpy.context.active_object.name='GhostIco'")
    check("exec dry_run rolled back over TCP", "dry_run" in text_of(b) and "GhostIco" in text_of(b), text_of(b))

    b = await call("scene", op="tree")
    check("scene tree shows WireCube without GhostIco", "WireCube" in text_of(b) and "GhostIco" not in text_of(b), text_of(b))

    b = await call("scene", op="inspect", targets="WireCube")
    insp_txt = text_of(b)
    check("scene inspect shows modifiers and material", "inspect WireCube" in insp_txt and "Subsurf" in insp_txt and "WireMat" in insp_txt, insp_txt)

    print("== validate + feel + lod ==")
    b = await call("validate", op="run")
    check("validate run clean over TCP", "validate:" in text_of(b) and "quality:" in text_of(b), text_of(b))
    b = await call("validate", op="quality")
    check("validate quality compact format", "WireCube" in text_of(b) and "100.0%q" in text_of(b), text_of(b))
    b = await call("feel", op="resting")
    check("feel resting compact format", "WireCube: resting" in text_of(b), text_of(b))
    b = await call("feel", op="contacts")
    check("feel contacts compact format", "WireCube:" in text_of(b), text_of(b))
    b = await call("lod", op="init", target="WireCube", levels=2)
    check("lod init over TCP", "✓ lod init WireCube" in text_of(b), text_of(b))
    b = await call("lod", op="open", target="WireCube", level=0)
    check("lod open over TCP", "lod w" in text_of(b) and "WireCube @ L0" in text_of(b), text_of(b))
    b = await call("lod", op="zoom", faces="0")
    check("lod zoom L0->L1 over TCP", "WireCube @ L1" in text_of(b), text_of(b))
    b = await call("lod", op="edit", push="10.0", crease_border=1.5)
    check("lod edit L1 (push + crease_border) over TCP", "✓ lod edit" in text_of(b) and "→ L2" in text_of(b) and "creased" in text_of(b), text_of(b))

    print("== inspect turnaround (cage wireframe + inline MCP Image) ==")
    out_png = os.path.join(OUT_DIR, "_wire_ta_cage.png")
    b = await call(
        "inspect",
        op="turnaround",
        style="wireframe",
        wireframe_basis="cage",
        tile_size=256,
        samples=6,
        filepath=_to_blender_path(out_png),
        return_image=True,
    )
    has_text = any(isinstance(x, TextContent) for x in b)
    has_img = any(isinstance(x, ImageContent) for x in b)
    check("turnaround returned text + inline ImageContent", has_text and (has_img or _BLENDER_IS_WIN), [type(x).__name__ for x in b])
    check("turnaround receipt says (cage)", "(cage)" in text_of(b), text_of(b))
    check("turnaround png exists on disk", os.path.isfile(out_png), out_png)
    try:
        os.remove(out_png)
    except OSError:
        pass

    print("== history undo/redo + file export ==")
    b = await call("history", op="undo", steps=1)
    check("history undo verified", "verified" in text_of(b), text_of(b))
    b = await call("history", op="redo", steps=1)
    check("history redo verified", "verified" in text_of(b), text_of(b))

    glb = os.path.join(OUT_DIR, "_wire_export.glb")
    b = await call("file", op="export", path=_to_blender_path(glb), targets="WireCube")
    check("file export glb succeeded", "✓ exported" in text_of(b) and os.path.isfile(glb), text_of(b))
    try:
        os.remove(glb)
    except OSError:
        pass

    blend_tmp = os.path.join(OUT_DIR, "_wire_open_test.blend")
    b = await call("file", op="save", path=_to_blender_path(blend_tmp))
    check("file save blend over TCP", "✓ saved" in text_of(b) and os.path.isfile(blend_tmp), text_of(b))
    b = await call("file", op="open", path=_to_blender_path(blend_tmp))
    check("file open blend over TCP returns cleanly", "✓ opened" in text_of(b), text_of(b))
    b = await call("lod", op="status", target="WireCube")
    check("server stays responsive after file open + LOD persisted", "WireCube" in text_of(b) and "c=" in text_of(b), text_of(b))
    try:
        os.remove(blend_tmp)
    except OSError:
        pass


def main():
    global _BLENDER_IS_WIN
    from server import instances as bb_inst
    cmd = bb_inst._detect_blender_cmd()
    if not cmd:
        raise RuntimeError("No Blender executable found")
    is_win_exe = cmd[0].lower().endswith(".exe")
    _BLENDER_IS_WIN = is_win_exe
    boot_root = ROOT
    if is_win_exe:
        boot_root = subprocess.check_output(["wslpath", "-w", ROOT], text=True).strip()
    boot = _BLENDER_BOOT.replace(repr(ROOT), repr(boot_root))
    proc = subprocess.Popen(
        cmd + ["--background", "--factory-startup", "--python-expr", boot],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    port = None
    try:
        deadline = time.time() + 25.0
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            if "WIRE_READY port=" in line:
                port = int(line.strip().split("port=")[1])
                break
        if port is None:
            raise RuntimeError("Headless Blender failed to emit WIRE_READY")
        print(f"Headless Blender TCP server ready on localhost:{port}")
        asyncio.run(run_wire_suite(port))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        _core.set_attached(None)

    print(f"\nWIRE SUMMARY: {passed} passed, {len(failures)} failed")
    if failures:
        for lbl, det in failures:
            print(f"  FAILED: {lbl} -> {det}")
        sys.exit(1)


if __name__ == "__main__":
    main()
