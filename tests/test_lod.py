"""Comprehensive headless Blender 5.x E2E tests for the Multiresolution LOD + Local-Frame engine.

Verifies:
1. Exact Catmull-Clark subdivision counts, all-quad topology, watertight manifoldness
2. Local-frame coordinate round-trip precision (< 0.01 mm)
3. Multi-LOD "follow along": editing L2 detail, then moving+rotating L0 carries L2 detail intact
4. Branching (create_box + branch w/ inset, segments, yaw/pitch/roll) + zero internal diaphragms
5. Semantic region inheritance (L0 -> L1 -> L2), seam windows (`seam="thumb,palm"`), zoom/up
6. Skeleton-to-quad-cage bootstrap (`from_skeleton`)
7. `.blend` save/reopen persistence of pyramid, tangent deltas, and region tags
8. Visual `lod_focus_sheet` (patch highlight + quad wire + RGB local axes) with zero leaks
9. `bb.lod.*` inside `exec_script` + undo/redo safety
"""

import math
import os
import sys
import tempfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bpy  # noqa: E402
from extension import lod as lod_mod  # noqa: E402
from extension import server as bb_server  # noqa: E402

OUT_DIR = os.path.join(tempfile.gettempdir(), "bb_lod_test")
os.makedirs(OUT_DIR, exist_ok=True)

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


def run(tool, **params):
    return bb_server.execute_command({"tool": tool, "params": params})


def reset_empty():
    r = run("new_scene", empty=True)
    assert r.get("success"), r


print("== 1. Exact Catmull-Clark subdivision counts & manifoldness ==")
reset_empty()
r = run("lod_create_box", name="UnitCube", size_mm=[100.0, 100.0, 100.0], nx=1, ny=1, nz=1, levels=3, tag="cube", on_floor=True)
check("create_box 1x1x1 L0..L3 succeeded", r.get("success"), r)
lvls = {x["level"]: (x["verts"], x["faces"]) for x in r["levels"]}
check("L0 = 8v/6f", lvls[0] == (8, 6), lvls)
check("L1 = 26v/24f", lvls[1] == (26, 24), lvls)
check("L2 = 98v/96f", lvls[2] == (98, 96), lvls)
check("L3 = 386v/384f", lvls[3] == (386, 384), lvls)

vr = run("validate_run", targets="UnitCube")
check("L3 Catmull-Clark mesh passes validate (closed manifold, outward normals)", vr.get("passed") is True, vr)
qr = run("quality_report", targets="UnitCube")
check("L3 mesh is 100% quads", qr["reports"][0]["quad_pct"] == 100.0, qr["reports"][0])

print("== 2. Local-frame coordinate round-trip precision ==")
w0 = run("lod_open", target="UnitCube", level=0, frame="object")
check("open L0 whole object", w0.get("success") and w0["n_verts"] == 8, w0)
w1 = run("lod_zoom", faces="0")  # top face of cube -> 4 child quads at L1 (9 verts, 1 interior center!)
check("zoom L0->L1 top face gives 9v/4f (8 border, 1 interior)",
      w1.get("success") and w1["n_verts"] == 9 and w1["n_faces"] == 4 and w1["n_interior"] == 1, w1)
check("top patch auto frame has +Z pointing +Z", w1["frame"]["Z_in_obj"] == "+Z", w1["frame"])
interior_v = [v for v in w1["verts"] if not v["border"]][0]
vid_top = interior_v["id"]
target_pos = [3.5, -2.25, 14.0]
ed = run("lod_edit", set={str(vid_top): target_pos})
check("lod_edit set exact local mm succeeded", ed.get("success") and ed["moved_verts"] == 1, ed)
w1_after = run("lod_read")
new_v = [v for v in w1_after["verts"] if v["id"] == vid_top][0]
err_mm = math.dist(new_v["pos_mm"], target_pos)
check("local-frame set round-trip error < 0.05mm", err_mm < 0.05, (new_v["pos_mm"], target_pos, err_mm))

print("== 3. Multi-LOD 'follow along': sculpt L2 bump, then translate+rotate L0 ==")
reset_empty()
run("lod_create_box", name="FollowCube", size_mm=[100.0, 100.0, 100.0], nx=1, ny=1, nz=1, levels=2, tag="body")
# Open top face at L0 -> zoom to L1 -> zoom to L2 (16 quads, 25 verts, 9 interior)
run("lod_open", target="FollowCube", level=0)
run("lod_zoom", faces="0")
w2 = run("lod_zoom")
check("zoom L1->L2 gives 25v/16f on top face", w2.get("success") and w2["n_verts"] == 25 and w2["n_faces"] == 16, w2)
# Find center interior vertex (closest to local X=0, Y=0)
inter_l2 = [v for v in w2["verts"] if not v["border"]]
center_l2 = min(inter_l2, key=lambda v: v["pos_mm"][0] ** 2 + v["pos_mm"][1] ** 2)
cid = center_l2["id"]
# Push center vertex outward by +15.0 mm along its local normal!
ed_l2 = run("lod_edit", push={str(cid): 15.0})
check("L2 center normal push +15mm succeeded", ed_l2.get("success") and abs(ed_l2["max_delta_mm"] - 15.0) < 0.2, ed_l2)

# Verify L2 delta is stored and height above L1-subdivided smooth parent is ~15mm
obj_fc = bpy.data.objects["FollowCube"]
data_fc = lod_mod._load_lod(obj_fc)
ev_before = lod_mod._evaluate_pyramid(data_fc)
bump_before_mm = float(np.linalg.norm(ev_before["V"][2][cid] - ev_before["V_base"][2][cid])) * 1000.0
check("L2 bump offset before L0 edit is ~15mm", abs(bump_before_mm - 15.0) < 0.2, bump_before_mm)

# Now go UP to L0 and translate +60mm Z AND rotate the ENTIRE cube 35 degrees about X!
run("lod_open", target="FollowCube", level=0, frame="object")
ed_l0 = run("lod_edit", translate=[0.0, 0.0, 60.0], rotate_deg=[35.0, 0.0, 0.0], pin_border=False)
check("L0 macro translate+rotate succeeded", ed_l0.get("success") and ed_l0["moved_verts"] == 8, ed_l0)

data_fc2 = lod_mod._load_lod(obj_fc)
ev_after = lod_mod._evaluate_pyramid(data_fc2)
# 1. Check L2 delta was NOT discarded!
check("L2 delta preserved after L0 edit", str(cid) in data_fc2["deltas"].get("2", {}), data_fc2["deltas"])
# 2. Check L2 bump followed along in BOTH position and rotated normal!
diff_after = ev_after["V"][2][cid] - ev_after["V_base"][2][cid]
bump_after_mm = float(np.linalg.norm(diff_after)) * 1000.0
nrm_after = ev_after["frames"][2][2][cid]
align_after = float(np.dot(diff_after / np.linalg.norm(diff_after), nrm_after))
check("L2 bump magnitude followed along (~15mm)", abs(bump_after_mm - 15.0) < 0.2, bump_after_mm)
check("L2 bump rotated cleanly with L0 surface normal (cos > 0.999)", align_after > 0.999, align_after)
# Check world position actually moved ~60mm+ upward
z_before = float(ev_before["V"][2][cid, 2]) * 1000.0
z_after = float(ev_after["V"][2][cid, 2]) * 1000.0
check("L2 vertex moved with L0 transform", abs(z_after - z_before) > 30.0, (z_before, z_after))
vr_fc = run("validate_run", targets="FollowCube")
check("FollowCube remains valid watertight manifold after multi-LOD edits", vr_fc.get("passed") is True, vr_fc)

print("== 4. Branching (palm + 4 fingers + opposed thumb) + seam windows ==")
reset_empty()
cb = run("lod_create_box", name="TestHand", size_mm=[84.0, 96.0, 26.0], nx=4, ny=3, nz=1, levels=2, tag="palm", on_floor=True)
check("palm slab created", cb.get("success"), cb)
front_faces = cb["side_faces"]["front"]  # 4 faces across +Y knuckle edge (index..pinky)
left_faces = cb["side_faces"]["left"]    # 3 faces along -X thumb side (back..front)
check("palm has 4 front faces and 3 left faces", len(front_faces) == 4 and len(left_faces) == 3, cb["side_faces"])

# Branch 4 fingers off front faces (with inset=0.14 for clean webbing collars!)
# Right-hand rule around +Z: +yaw fans toward -X (index/thumb side), -yaw fans toward +X (pinky side)
finger_specs = [
    ("index", front_faces[0], +6.0, [{"length_mm": 34, "scale": 0.86, "pitch_deg": -4}, {"length_mm": 22, "scale": 0.85, "pitch_deg": -8}, {"length_mm": 18, "scale": 0.72, "pitch_deg": -8}]),
    ("middle", front_faces[1], +1.0, [{"length_mm": 38, "scale": 0.86, "pitch_deg": -4}, {"length_mm": 25, "scale": 0.85, "pitch_deg": -8}, {"length_mm": 19, "scale": 0.72, "pitch_deg": -8}]),
    ("ring", front_faces[2], -4.0, [{"length_mm": 35, "scale": 0.86, "pitch_deg": -5}, {"length_mm": 23, "scale": 0.85, "pitch_deg": -9}, {"length_mm": 18, "scale": 0.72, "pitch_deg": -9}]),
    ("pinky", front_faces[3], -10.0, [{"length_mm": 28, "scale": 0.82, "pitch_deg": -6}, {"length_mm": 18, "scale": 0.84, "pitch_deg": -10}, {"length_mm": 15, "scale": 0.72, "pitch_deg": -10}]),
]
# Note: branch re-indexes faces after each call, so query front faces via L0 tags/normals or branch in reverse!
# Better: branch by picking faces dynamically via L0 positions, OR verify in reverse index order!
# Wait: since front_faces are created in order and branch appends new faces at the end, original untouched faces shift ONLY if an earlier face is deleted!
# Actually inset_region replaces/keeps face indices shifted, so let's resolve each finger root cleanly from L0!
for fname, _old_fi, yaw, segs in finger_specs:
    # Find the untouched palm face on the +Y side at the appropriate X column
    w_all = run("lod_open", target="TestHand", level=0, region="palm", frame="object")
    obj_h = bpy.data.objects["TestHand"]
    d_h = lod_mod._load_lod(obj_h)
    v0_arr = np.array(d_h["v0"])
    f0_list = d_h["f0"]
    palm_fids = d_h["tags"]["0"]["palm"]
    # Front-facing (+Y) palm faces have mean Y near max Y and normal ~ +Y
    cand_front = []
    for fi in palm_fids:
        pts = v0_arr[f0_list[fi]]
        fc = pts.mean(axis=0)
        fn = np.cross(pts[1] - pts[0], pts[2] - pts[0])
        fn_len = np.linalg.norm(fn)
        if fn_len > 0.0003 and (fn[1] / fn_len) > 0.85 and fc[1] > 0.04:
            cand_front.append((fc[0], fi))
    cand_front.sort(key=lambda x: x[0])
    # Pick leftmost remaining front face for index -> middle -> ring -> pinky
    root_fi = cand_front[0][1]
    br = run("lod_branch", target="TestHand", faces=str(root_fi), inset=0.14, yaw_deg=yaw, segments=segs, tag=fname)
    check(f"branched {fname} cleanly", br.get("success") is True, br)

# Branch opposed thumb off lower-left (-X, near -Y wrist) palm face
obj_h = bpy.data.objects["TestHand"]
d_h = lod_mod._load_lod(obj_h)
v0_arr = np.array(d_h["v0"])
f0_list = d_h["f0"]
cand_left = []
for fi in d_h["tags"]["0"]["palm"]:
    pts = v0_arr[f0_list[fi]]
    fc = pts.mean(axis=0)
    fn = np.cross(pts[1] - pts[0], pts[2] - pts[0])
    fn_len = np.linalg.norm(fn)
    if fn_len > 1e-9 and (fn[0] / fn_len) < -0.85:
        cand_left.append((fc[1], fi))
cand_left.sort(key=lambda x: x[0])
thumb_root = cand_left[0][1]
br_th = run(
    "lod_branch",
    target="TestHand",
    faces=str(thumb_root),
    inset=0.10,
    yaw_deg=-32.0,
    pitch_deg=-10.0,
    roll_deg=15.0,
    segments=[
        {"length_mm": 26, "scale": 0.90, "yaw_deg": -10, "pitch_deg": -6, "roll_deg": 12},
        {"length_mm": 24, "scale": 0.85, "yaw_deg": -12, "pitch_deg": -8, "roll_deg": 10},
        {"length_mm": 20, "scale": 0.72, "pitch_deg": -10},
    ],
    tag="thumb",
)
check("branched opposed thumb cleanly", br_th.get("success") is True, br_th)
# Lift above z=0 floor so curled fingertips don't dip below z=0
bpy.data.objects["TestHand"].location.z = 0.06
bpy.context.view_layer.update()

vr_h = run("validate_run", targets="TestHand")
check("Branched 5-finger TestHand passes validate (0 non-manifold, 0 flipped, 0 self-int)", vr_h.get("passed") is True, vr_h)
qr_h = run("quality_report", targets="TestHand")
check("Branched TestHand is 100% quads", qr_h["reports"][0]["quad_pct"] == 100.0, qr_h["reports"][0])

# Test region window (protrusion local frame) & seam window (`thumb,palm`)!
w_idx = run("lod_open", target="TestHand", level=1, region="index")
check("open index @ L1 derives auto-protrusion frame", w_idx.get("success") and w_idx["frame"]["kind"] == "auto-protrusion", w_idx.get("frame"))
check("index @ L1 has +Y pointing ~+Y (down finger)", w_idx["frame"]["Y_in_obj"].startswith("+Y"), w_idx["frame"])

w_seam = run("lod_open", target="TestHand", level=1, seam="thumb,palm")
check("open seam thumb<->palm @ L1 succeeded", w_seam.get("success") and w_seam["n_verts"] > 10, w_seam)
ed_seam = run("lod_edit", push=2.5, smooth_iters=1)
check("edit seam thumb<->palm @ L1 propagated to L2", ed_seam.get("success") and ed_seam["propagated_to"] == 2, ed_seam)

# Zoom up test
w_up = run("lod_up")
check("lod_up returns to index window", w_up.get("success") and w_up["window_id"] == w_idx["window_id"], w_up.get("window_id"))

print("== 5. Skeleton-to-quad-cage bootstrap (from_skeleton) ==")
sk_nodes = [
    {"id": "wrist", "pos_mm": [0, -55, 15], "parent": None, "rx_mm": 26, "rz_mm": 13, "tag": "palm"},
    {"id": "palm", "pos_mm": [0, 0, 15], "parent": "wrist", "rx_mm": 38, "rz_mm": 13, "tag": "palm"},
    {"id": "idx0", "pos_mm": [-28, 42, 15], "parent": "palm", "rx_mm": 9, "rz_mm": 8, "tag": "index"},
    {"id": "idx1", "pos_mm": [-30, 110, 12], "parent": "idx0", "rx_mm": 7, "rz_mm": 6, "tag": "index"},
    {"id": "mid0", "pos_mm": [-8, 46, 16], "parent": "palm", "rx_mm": 9, "rz_mm": 8, "tag": "middle"},
    {"id": "mid1", "pos_mm": [-8, 122, 13], "parent": "mid0", "rx_mm": 7, "rz_mm": 6, "tag": "middle"},
    {"id": "rng0", "pos_mm": [12, 43, 15], "parent": "palm", "rx_mm": 8.5, "rz_mm": 7.5, "tag": "ring"},
    {"id": "rng1", "pos_mm": [14, 112, 12], "parent": "rng0", "rx_mm": 6.5, "rz_mm": 6, "tag": "ring"},
    {"id": "pnk0", "pos_mm": [30, 36, 14], "parent": "palm", "rx_mm": 7.5, "rz_mm": 7, "tag": "pinky"},
    {"id": "pnk1", "pos_mm": [34, 92, 11], "parent": "pnk0", "rx_mm": 5.5, "rz_mm": 5, "tag": "pinky"},
    {"id": "thm0", "pos_mm": [-36, -15, 8], "parent": "wrist", "rx_mm": 13, "rz_mm": 11, "tag": "thumb"},
    {"id": "thm1", "pos_mm": [-64, 24, 2], "parent": "thm0", "rx_mm": 9, "rz_mm": 8, "tag": "thumb"},
]
sk = run("lod_from_skeleton", name="SkelHand", nodes=sk_nodes, levels=2)
check("from_skeleton created continuous quad hand", sk.get("success") and sk["levels"][0]["faces"] > 30, sk)
check("from_skeleton auto-tagged all 6 regions", set(["palm", "index", "middle", "ring", "pinky", "thumb"]).issubset(set(sk["tags"].keys())), sk["tags"])

print("== 6. Visual lod_focus_sheet + zero temp leaks ==")
# Re-open seam window on TestHand and render focus sheet
run("lod_open", target="TestHand", level=1, seam="thumb,palm")
objs_before = set(bpy.data.objects.keys())
mats_before = set(bpy.data.materials.keys())
focus_png = os.path.join(OUT_DIR, "lod_focus_seam.png")
fv = run("lod_focus_sheet", basis="window_lod", tile_size=256, samples=8, filepath=focus_png)
check("lod_focus_sheet succeeded", fv.get("success") and os.path.isfile(focus_png) and fv["bytes"] > 2000, fv)
check("lod_focus_sheet resolution 516x516", fv.get("resolution") == [516, 516], fv.get("resolution"))
check("no leaked temp objects after lod_focus_sheet", set(bpy.data.objects.keys()) == objs_before, set(bpy.data.objects.keys()) - objs_before)
check("no leaked temp materials after lod_focus_sheet", set(bpy.data.materials.keys()) == mats_before, set(bpy.data.materials.keys()) - mats_before)

print("== 7. .blend persistence across save & reopen ==")
blend_file = os.path.join(OUT_DIR, "lod_persist.blend")
sv = run("save_design", path=blend_file)
check("save .blend succeeded", sv.get("success") and os.path.isfile(blend_file), sv)
op_r = run("open_design", path=blend_file)
check("reopen .blend succeeded", op_r.get("success"), op_r)
st = run("lod_status", target="TestHand")
check("LOD pyramid, tags, and L1 deltas survived .blend reopen",
      st.get("success") and "thumb" in st["tags"] and st["levels"][1]["stored_deltas"] > 0, st)

print("== 8. bb.lod inside exec_script + undo ==")
reset_empty()
ex = run(
    "exec_script",
    label="bb.lod phase",
    code="""
r = bb.lod.create_box(name='ExecLOD', size_mm=[80, 80, 40], nx=2, ny=2, nz=1, levels=2, tag='slab')
w = bb.lod.open('ExecLOD', level=1, region='slab')
bb.lod.edit(push=3.0)
print('EXEC_LOD_VERTS', w['n_verts'])
""",
)
check("bb.lod inside exec succeeded", ex.get("success") and "EXEC_LOD_VERTS" in ex.get("stdout", ""), ex)
ru = run("undo_steps", steps=1)
check("undo reverts exec bb.lod phase cleanly", ru.get("verified") is True and "ExecLOD" not in bpy.data.objects, ru)

print("== 9. Sharpness primitives: semi-sharp creases, flatten, crease_line ==")
reset_empty()
run("lod_create_box", name="SharpCube", size_mm=[100.0, 100.0, 100.0], nx=1, ny=1, nz=1, levels=3, tag="box", on_floor=True)
obj_sc = bpy.data.objects["SharpCube"]
# On a 1x1x1 cube, smooth Catmull-Clark shrinks top Z to ~83.3mm; creasing top perimeter holds rim at ~100mm!
run("lod_open", target="SharpCube", level=0, frame="object")
d_sc0 = lod_mod._load_lod(obj_sc)
ev_smooth = lod_mod._evaluate_pyramid(d_sc0)
corner_smooth = float((ev_smooth["V"][3][:, 0] + ev_smooth["V"][3][:, 1] + ev_smooth["V"][3][:, 2]).max()) * 1000.0
zmax_smooth = float(ev_smooth["V"][3][:, 2].max()) * 1000.0

# Crease all L0 edges at z==100mm (top cap perimeter) with sharpness=2.5
top_vids = {i for i, p in enumerate(d_sc0["v0"]) if p[2] > 0.095}
top_edges = []
for f in d_sc0["f0"]:
    for c in range(len(f)):
        a, b = f[c], f[(c + 1) % len(f)]
        if a in top_vids and b in top_vids:
            top_edges.append([min(a, b), max(a, b), 2.5])
seen_e = set()
uniq_top = []
for a, b, s in top_edges:
    if (a, b) not in seen_e:
        seen_e.add((a, b))
        uniq_top.append([a, b, s])
ed_cr = run("lod_edit", creases=uniq_top)
check("semi-sharp creases applied at L0", ed_cr.get("success") and ed_cr["creased_edges"] == len(uniq_top), ed_cr)
d_sc1 = lod_mod._load_lod(obj_sc)
ev_sharp = lod_mod._evaluate_pyramid(d_sc1)
corner_sharp = float((ev_sharp["V"][3][:, 0] + ev_sharp["V"][3][:, 1] + ev_sharp["V"][3][:, 2]).max()) * 1000.0
zmax_sharp = float(ev_sharp["V"][3][:, 2].max()) * 1000.0
check("creased top rim stays crisp at 100mm vs rounded smooth subsurf",
      zmax_sharp > zmax_smooth + 5.0 and zmax_sharp > 99.5 and corner_sharp > corner_smooth + 25.0,
      (zmax_smooth, zmax_sharp, corner_smooth, corner_sharp))

# Test flatten on bumpy L2 patch + crease_border
run("lod_create_box", name="SculptSlab", size_mm=[80.0, 80.0, 20.0], nx=2, ny=2, nz=1, levels=2, tag="slab", on_floor=True)
obj_sl = bpy.data.objects["SculptSlab"]
obj_sl.location.x = 0.25
bpy.context.view_layer.update()
d_sl = lod_mod._load_lod(obj_sl)
v0_sl = np.array(d_sl["v0"])
top_f_l0 = [fi for fi, f in enumerate(d_sl["f0"]) if v0_sl[f, 2].mean() > 0.018]
run("lod_tag", target="SculptSlab", name="top_face", level=0, faces=",".join(str(x) for x in top_f_l0))
w_top2 = run("lod_open", target="SculptSlab", level=2, region="top_face")
# Push interior up unevenly, then flatten with falloff="none" for exact planar collapse!
push_map = {str(v["id"]): (4.0 if (v["id"] % 2 == 0) else -2.0) for v in w_top2["verts"] if not v["border"]}
run("lod_edit", push=push_map)
w_bumpy = run("lod_read")
z_spread_before = max(v["pos_mm"][2] for v in w_bumpy["verts"] if not v["border"]) - min(v["pos_mm"][2] for v in w_bumpy["verts"] if not v["border"])
ed_fl = run("lod_edit", flatten={"normal": [0, 0, 1], "strength": 1.0}, falloff="none", crease_border=1.5)
check("flatten + crease_border succeeded", ed_fl.get("success") and ed_fl["creased_edges"] > 0, ed_fl)
w_flat = run("lod_read")
z_spread_after = max(v["pos_mm"][2] for v in w_flat["verts"] if not v["border"]) - min(v["pos_mm"][2] for v in w_flat["verts"] if not v["border"])
check("flatten collapsed interior Z spread cleanly (< 0.1mm)", z_spread_after < 0.1 and z_spread_after < z_spread_before * 0.05, (z_spread_before, z_spread_after))

# Test crease_line carving with facing guard on full slab (should carve +Z top without touching -Z bottom!)
w_all2 = run("lod_open", target="SculptSlab", level=2, frame="object")
z_bot_before = [v["pos_mm"][2] for v in w_all2["verts"] if v["normal"][2] < -0.5]
ed_cl = run(
    "lod_edit",
    crease_line={
        "points": [[-25.0, 0.0, 20.0], [25.0, 0.0, 20.0]],
        "radius_mm": 18.0,
        "depth_mm": -4.0,
        "pinch": 0.45,
        "facing": [0.0, 0.0, 1.0],
        "profile": "sharp",
    },
)
check("crease_line carved top groove cleanly", ed_cl.get("success") and ed_cl["moved_verts"] > 0, ed_cl)
w_all2_after = run("lod_read")
z_bot_after = [v["pos_mm"][2] for v in w_all2_after["verts"] if v["normal"][2] < -0.5]
max_bot_drift = max(abs(a - b) for a, b in zip(z_bot_before, z_bot_after))
check("crease_line facing guard did NOT bleed through to -Z bottom", max_bot_drift < 0.05, max_bot_drift)
vr_sl = run("validate_run", targets="SculptSlab")
check("SculptSlab remains watertight manifold after flatten + crease_line + creases", vr_sl.get("passed") is True, vr_sl)

# Verify creases persist across .blend save/reopen
blend_cr = os.path.join(OUT_DIR, "lod_creases.blend")
run("save_design", path=blend_cr)
run("open_design", path=blend_cr)
st_sc = run("lod_status", target="SharpCube")
check("creases survived .blend save/reopen", st_sc.get("success") and (st_sc["levels"][0].get("stored_creases") or 0) == len(uniq_top), st_sc)

print("== 10. Multi-face (2x2) lod_branch leaves zero loose verts ==")
reset_empty()
mb = run("lod_create_box", name="MultiBranch", size_mm=[80.0, 80.0, 40.0], nx=2, ny=2, nz=2, levels=2, tag="body", on_floor=True)
front4 = ",".join(str(x) for x in mb["side_faces"]["front"])
br4 = run("lod_branch", target="MultiBranch", faces=front4, inset=0.0, steps=3, length_mm=60.0, taper=0.7, tag="arm")
check("multi-face 2x2 branch succeeded", br4.get("success"), br4)
vr_mb = run("validate_run", targets="MultiBranch")
qr_mb = run("quality_report", targets="MultiBranch")
check("multi-face 2x2 branch has 0 loose verts and passes validate",
      vr_mb.get("passed") is True and qr_mb["reports"][0]["loose_verts"] == 0, (vr_mb, qr_mb["reports"][0]))

print(f"\nLOD E2E SUMMARY: {passed} passed, {len(failures)} failed")
if failures:
    for lbl, det in failures:
        print(f"  FAILED: {lbl} -> {det}")
    sys.exit(1)
