"""Headless E2E test suite for Blender Buttons scene-assembly & interactive iteration upgrades.

Usage:
  flatpak run org.blender.Blender --background --python /home/restless/workspace/blender-buttons/tests/test_scene_assembly.py
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bpy  # noqa: E402
from extension import common, server as bb_server, state  # noqa: E402

OUT_DIR = "/home/restless/.gemini/antigravity-cli/brain/77100140-cb13-4955-be66-a2d44966864e/scratch/bb_sa_test"
os.makedirs(OUT_DIR, exist_ok=True)

failures = []
passed = 0


def check(label, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"  ok    {label}")
    else:
        failures.append((label, detail))
        print(f"  FAIL  {label}  ::  {detail}")


def run(tool, **params):
    return bb_server.execute_command({"tool": tool, "params": params})


def reset_empty():
    r = run("new_scene", empty=True)
    assert r.get("success"), r


print("== 1. Collection Instance geometry, status, inspect, describe, resting, contacts ==")
reset_empty()
r = run(
    "exec_script",
    label="build proto and instance",
    code="""
proto = bpy.data.collections.new('Proto_Crate')
bpy.context.scene.collection.children.link(proto)
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1.0)
me = bpy.data.meshes.new('CrateMesh')
bm.to_mesh(me)
bm.free()
mobj = bpy.data.objects.new('CrateMesh', me)
mobj.scale = (0.6, 0.4, 0.5)
mobj.location = (0.0, 0.0, 0.25)
proto.objects.link(mobj)
mat, _, _, _ = bb.ensure_material('CrateMat', base_color=(0.6, 0.4, 0.2), roughness=0.55)
mobj.data.materials.append(mat)
bb.hide_collection('Proto_Crate', hide=True)

# Floor slab
bm2 = bmesh.new()
bmesh.ops.create_cube(bm2, size=1.0)
me2 = bpy.data.meshes.new('FloorSlab')
bm2.to_mesh(me2)
bm2.free()
fl = bpy.data.objects.new('FloorSlab', me2)
fl.scale = (6.0, 6.0, 0.2)
fl.location = (0.0, 0.0, -0.1)
bpy.context.scene.collection.objects.link(fl)

# Two instances: CrateA seated on FloorSlab (z=0.0), CrateB floating at z=0.4
for nm, loc in (('CrateA', (0.0, 0.0, 0.0)), ('CrateB', (1.2, 0.0, 0.4))):
    emp = bpy.data.objects.new(nm, None)
    emp.instance_type = 'COLLECTION'
    emp.instance_collection = proto
    emp.location = loc
    bpy.context.scene.collection.objects.link(emp)
""",
)
check("setup exec succeeded", r.get("success"), r.get("error"))

ca = bpy.data.objects["CrateA"]
cb = bpy.data.objects["CrateB"]
bba = common.world_bbox(ca)
check("world_bbox on instance matches real dims", abs((bba[3] - bba[0]) - 0.6) < 0.01 and abs((bba[5] - bba[2]) - 0.5) < 0.01, bba)

st = run("get_blender_status", focus="CrateA")["status"]
check("status includes instance_collection & real dims", st.get("instance_collection") == "Proto_Crate" and abs(st["dimensions"][2] - 0.5) < 0.01, st)

ins = run("inspect_object", target="CrateA")
check("inspect_object reports instanced tris & materials", ins.get("success") and ins.get("instanced_unique_tris") == 12 and len(ins.get("materials", [])) >= 1, ins)

desc = run("describe", name="CrateA")
check("describe includes dimensions & instance info", desc.get("success") and "collection instance" in desc["description"] and "size 0.6" in desc["description"], desc)

tree = run("get_scene_tree")["tree"]
check("scene tree tags [INST→Proto_Crate]", "[INST→Proto_Crate]" in tree, tree)

rst = run("check_resting", targets="CrateA,CrateB")
rmap = {x["object"]: x for x in rst.get("resting", [])}
check("resting sees CrateA resting on FloorSlab", rmap.get("CrateA", {}).get("state") == "resting" and rmap.get("CrateA", {}).get("support") == "FloorSlab", rmap)
check("resting sees CrateB floating", rmap.get("CrateB", {}).get("state") == "floating", rmap)

cts = run("check_contacts", targets="CrateA")
check("contacts sees CrateA touching FloorSlab", cts.get("success") and cts["contacts"][0]["relation"] == "connected", cts)

ta_path = os.path.join(OUT_DIR, "inst_ta.png")
ta = run("turnaround_sheet", targets="CrateA", style="clay", tile_size=256, samples=4, filepath=ta_path)
check("turnaround_sheet renders Collection Instance", ta.get("success") and os.path.isfile(ta_path) and os.path.getsize(ta_path) > 1000, ta)

print("== 2. OpenUSD export + import_asset (isolation, normalization, reuse) + place_instance ==")
usd_path = os.path.join(OUT_DIR, "test_prop.usda")
# Export CrateMesh (temporarily export from isolated mesh)
reset_empty()
r = run(
    "exec_script",
    label="make exportable prop",
    code="""
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1.0)
me = bpy.data.meshes.new('PropBox')
bm.to_mesh(me)
bm.free()
o = bpy.data.objects.new('PropBox', me)
o.scale = (0.5, 0.3, 0.8)
o.location = (2.0, 3.0, 1.5)  # intentionally off-origin to test normalization!
bpy.context.scene.collection.objects.link(o)
""",
)
exp = run("export_mesh", path=usd_path, targets="PropBox")
check("usda export succeeds", exp.get("success") and os.path.isfile(usd_path), exp)

reset_empty()
ia = run("import_asset", path=usd_path, name="UnitProp", collection="Props", loc="1,2,0", rot_deg="0,0,45")
check("import_asset succeeds & normalizes", ia.get("success") and ia.get("normalized") is True and ia.get("proto_collection") == "Proto_UnitProp", ia)
up_obj = bpy.data.objects.get("UnitProp")
check("imported instance bottom-center sits at Z=0", up_obj is not None and abs(common.world_bbox(up_obj)[2]) < 0.01, common.world_bbox(up_obj) if up_obj else None)

ia2 = run("import_asset", path=usd_path, name="UnitProp", collection="Props", instance_name="UnitProp_2", loc="-1,0,0")
check("import_asset reuse=True skips re-import", ia2.get("success") and ia2.get("reused") is True and ia2.get("instance_name") == "UnitProp_2", ia2)

pi = run("place_instance", proto="UnitProp", name="UnitProp_3", collection="Props", loc="0,-2,0", rot_deg="0,0,90")
check("place_instance succeeds", pi.get("success") and pi.get("instance_name") == "UnitProp_3", pi)

print("== 3. Live selection raycasts + 9-point flush snap with proud trim bar ==")
r = run(
    "exec_script",
    label="wall with proud trim + floating sign",
    code="""
# Wall at X = 3.0 (inner face at X = 3.0)
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=1.0)
me = bpy.data.meshes.new('Wall')
bm.to_mesh(me)
bm.free()
w = bpy.data.objects.new('Wall', me)
w.scale = (0.2, 4.0, 3.0)
w.location = (3.1, 0.0, 1.5)
bpy.context.scene.collection.objects.link(w)

# Proud trim bar at X = 2.95 (inner face at X = 2.95, protrudes 5cm into room across lower corner of sign!)
bm_t = bmesh.new()
bmesh.ops.create_cube(bm_t, size=1.0)
me_t = bpy.data.meshes.new('TrimBar')
bm_t.to_mesh(me_t)
bm_t.free()
tb = bpy.data.objects.new('TrimBar', me_t)
tb.scale = (0.05, 4.0, 0.1)
tb.location = (2.975, 0.0, 1.25)
bpy.context.scene.collection.objects.link(tb)

# Floating Sign instance (0.02m thick x 0.8m wide x 0.8m tall) placed at X = 2.5 (0.45m off trim bar!)
proto_s = bpy.data.collections.new('Proto_Sign')
bpy.context.scene.collection.children.link(proto_s)
bm_s = bmesh.new()
bmesh.ops.create_cube(bm_s, size=1.0)
me_s = bpy.data.meshes.new('SignMesh')
bm_s.to_mesh(me_s)
bm_s.free()
so = bpy.data.objects.new('SignMesh', me_s)
so.scale = (0.02, 0.8, 0.8)
so.location = (0.0, 0.0, 0.4)
proto_s.objects.link(so)
bb.hide_collection('Proto_Sign', hide=True)

sign = bpy.data.objects.new('FloatingSign', None)
sign.instance_type = 'COLLECTION'
sign.instance_collection = proto_s
sign.location = (2.5, 0.0, 1.2)
bpy.context.scene.collection.objects.link(sign)

bpy.ops.object.select_all(action='DESELECT')
sign.select_set(True)
bpy.context.view_layer.objects.active = sign
""",
)
check("wall+sign setup ok", r.get("success"), r.get("error"))

sel = run("get_selection")
check("get_selection sees FloatingSign & wall gap", sel.get("success") and sel["active"] == "FloatingSign" and sel["selected"][0]["nearby_surfaces"]["+X"]["gap_mm"] > 400.0, sel)

# Verify snap_flush hits TrimBar (not clipping through to Wall!) and leaves ~2mm gap
sn = run("snap_flush", direction="auto", offset=0.002, grid=3)
check("snap_flush hits TrimBar with ~2mm gap", sn.get("success") and sn["snapped"][0]["hit_object"] == "TrimBar" and abs(sn["snapped"][0]["verified_gap_mm"] - 2.0) < 0.8, sn)

# Also verify selection works while world_locked!
state._world_locked = True
sel_locked = run("get_selection")
check("get_selection works while world_locked (read-only)", sel_locked.get("success") is True, sel_locked)
state._world_locked = False

print("== 4. vram_audit & dedup_images ==")
img_path = os.path.join(OUT_DIR, "dup_tex.png")
img_tmp = bpy.data.images.new("_tmp_gen", width=32, height=32)
img_tmp.filepath_raw = img_path
img_tmp.file_format = 'PNG'
img_tmp.save()
bpy.data.images.remove(img_tmp)

im1 = bpy.data.images.load(img_path, check_existing=False)
im2 = bpy.data.images.load(img_path, check_existing=False)
m1 = bpy.data.materials.new("DupMat1")
if m1.node_tree is None:
    m1.use_nodes = True
t1 = m1.node_tree.nodes.new("ShaderNodeTexImage")
t1.image = im1
m2 = bpy.data.materials.new("DupMat2")
if m2.node_tree is None:
    m2.use_nodes = True
t2 = m2.node_tree.nodes.new("ShaderNodeTexImage")
t2.image = im2

va = run("vram_audit")
check("vram_audit detects duplicate image", va.get("success") and va.get("duplicate_images", 0) >= 1, va)
dd = run("dedup_images")
check("dedup_images removes duplicate & remaps node", dd.get("success") and dd.get("removed", 0) >= 1 and t1.image == t2.image, dd)

print("== 5. calibrate_assets contact sheet ==")
cal_path = os.path.join(OUT_DIR, "calib_sheet.png")
cal = run("calibrate_assets", targets="FloatingSign,Wall", tile_size=256, samples=4, filepath=cal_path)
check("calibrate_assets produces labeled PNG sheet", cal.get("success") and cal.get("count") == 2 and os.path.isfile(cal_path) and os.path.getsize(cal_path) > 1000, cal)

print("== 6. Off-thread busy ping heartbeat over real TCP ==")
state.PORT_MIN = 8780
state.PORT_MAX = 8785
sock = bb_server.bind_free_port()
assert sock is not None, "no free port in 8780..8784"
state._running = True
state._last_ping_cache = {"version": "2.0.0", "label": "sa-test", "mesh_count": 3, "blender_version": "5.3.0", "pid": os.getpid()}
srv_t = threading.Thread(target=bb_server.server_loop, args=(sock,), daemon=True)
srv_t.start()
state._active_job = {"tool": "import_asset", "label": "heavy_usd", "started_at": time.time() - 4.2}
try:
    t0 = time.perf_counter()
    with socket.create_connection(("localhost", state.PORT), timeout=1.0) as cs:
        cs.sendall((json.dumps({"tool": "ping", "params": {}}) + "\n").encode())
        raw = b""
        while b"\n" not in raw:
            ch = cs.recv(4096)
            if not ch:
                break
            raw += ch
    dt = time.perf_counter() - t0
    ping_res = json.loads(raw.decode().strip())
    check("busy ping answered off-thread in <0.5s", dt < 0.5 and ping_res.get("busy") is True and ping_res.get("active_job", {}).get("tool") == "import_asset", (dt, ping_res))
finally:
    state._active_job = None
    state._running = False
    srv_t.join(timeout=2.0)

print(f"\nSUMMARY: {passed} passed, {len(failures)} failed")
if failures:
    for lbl, det in failures:
        print(f"  FAILED: {lbl} -> {det}")
    sys.exit(1)
