"""Comprehensive headless E2E test suite for Blender Buttons v2.

Usage:
  flatpak run org.blender.Blender --background --python /home/restless/workspace/blender-buttons/v2/tests/test_e2e_v2.py
"""

import math
import os
import sys
import tempfile

V2_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, V2_ROOT)

import bpy  # noqa: E402
from extension import server as bb_server  # noqa: E402
from extension import state  # noqa: E402

OUT_DIR = os.path.join(tempfile.gettempdir(), "bb_e2e_test")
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


print("== 1. exec: inline + path (__name__ == '__main__') + raw bpy diffing ==")
reset_empty()
r = run(
    "exec_script",
    label="raw bmesh quad box",
    code="""
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=0.4)
me = bpy.data.meshes.new('QuadBox')
bm.to_mesh(me)
bm.free()
obj = bpy.data.objects.new('QuadBox', me)
bpy.context.scene.collection.objects.link(obj)
obj.location = (0, 0, 0.2)
mat, bsdf, _, _ = bb.ensure_material('BoxMat', base_color=(0.8, 0.3, 0.2), roughness=0.4)
obj.data.materials.append(mat)
print("BUILT_BOX_OK")
""",
)
check("inline exec succeeds", r.get("success"), r.get("error"))
check("raw bmesh created tracked", r.get("created") == ["QuadBox"], r.get("created"))
check("new material tracked", "BoxMat" in (r.get("new_materials") or []), r.get("new_materials"))
check("stdout captured", "BUILT_BOX_OK" in (r.get("stdout") or ""), r.get("stdout"))
check("single op_id assigned", bool(r.get("op_id")), r.get("op_id"))
check("validate passed on clean quad box", r.get("validate", {}).get("passed") is True, r.get("validate"))

# Path execution with if __name__ == "__main__":
tmp_py = os.path.join(OUT_DIR, "_v2_main_test.py")
with open(tmp_py, "w", encoding="utf-8") as fh:
    fh.write(
        """import bpy, bmesh
def main():
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.2)
    me = bpy.data.meshes.new('PathCube')
    bm.to_mesh(me)
    bm.free()
    o = bpy.data.objects.new('PathCube', me)
    o.location = (0.8, 0, 0.1)
    bpy.context.scene.collection.objects.link(o)
    print("MAIN_EXECUTED")
if __name__ == "__main__":
    main()
"""
    )
r = run("exec_script", path=tmp_py)
check("path exec succeeds", r.get("success"), r.get("error"))
check("path exec ran __main__", "PathCube" in (r.get("created") or []) and "MAIN_EXECUTED" in (r.get("stdout") or ""), r)

# Touched + deleted tracking
r = run(
    "exec_script",
    label="move and delete",
    code="bpy.data.objects['QuadBox'].location.x = 0.5\nbpy.data.objects.remove(bpy.data.objects['PathCube'], do_unlink=True)",
)
check("touched tracked", "QuadBox" in (r.get("touched") or []), r.get("touched"))
check("deleted tracked", "PathCube" in (r.get("deleted") or []), r.get("deleted"))

print("== 2. exec: dry_run, exception rollback, strict rollback ==")
before_objs = set(bpy.data.objects.keys())
r = run(
    "exec_script",
    label="dry run sphere",
    dry_run=True,
    code="bpy.ops.mesh.primitive_uv_sphere_add(radius=0.2, location=(2, 0, 0.2)); bpy.context.active_object.name = 'GhostSphere'",
)
check("dry_run succeeds", r.get("success") and r.get("dry_run") is True, r)
check("dry_run reported GhostSphere created", "GhostSphere" in (r.get("created") or []), r.get("created"))
check("dry_run rolled back cleanly", set(bpy.data.objects.keys()) == before_objs, (before_objs, set(bpy.data.objects.keys())))

r = run(
    "exec_script",
    label="exploding script",
    code="bpy.ops.mesh.primitive_cube_add(location=(3,0,1)); bpy.context.active_object.name='BoomCube'; raise RuntimeError('boom')",
)
check("exception exec failed", r.get("success") is False and r.get("rolled_back") is True, r)
check("exception rolled back BoomCube", "BoomCube" not in bpy.data.objects, list(bpy.data.objects.keys()))

r = run(
    "exec_script",
    label="strict below floor",
    strict=True,
    code="bm=bmesh.new(); bmesh.ops.create_cube(bm, size=0.4); me=bpy.data.meshes.new('Bad'); bm.to_mesh(me); bm.free(); o=bpy.data.objects.new('BadFloor', me); o.location=(0,0,-0.5); bpy.context.scene.collection.objects.link(o)",
)
check("strict failed on below_floor", r.get("success") is False and r.get("rollback_reason") == "strict_validate", r)
check("strict rolled back BadFloor", "BadFloor" not in bpy.data.objects, list(bpy.data.objects.keys()))

print("== 3. exec: single undo/redo + SPEC-15 baseline sync & external lock ==")
reset_empty()
r = run(
    "exec_script",
    label="two parts phase",
    code="""
for nm, x in (('PartA', -0.4), ('PartB', 0.4)):
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.2); me = bpy.data.meshes.new(nm); bm.to_mesh(me); bm.free()
    o = bpy.data.objects.new(nm, me); o.location = (x, 0, 0.1); bpy.context.scene.collection.objects.link(o)
""",
)
check("two parts created", r.get("created") == ["PartA", "PartB"], r.get("created"))
# SPEC-15 check right after exec (MUST NOT lock!)
state.detect_external_mutation()
check("no false SPEC-15 lock after exec", state._world_locked is False, state._lock_info)

# Simulate genuine external UI edit
bpy.data.objects["PartA"].location.z = 0.77
state.detect_external_mutation()
check("real external edit latches SPEC-15 lock", state._world_locked is True)
ack = run("acknowledge_mutation")
check("acknowledge clears lock", ack.get("acknowledged") is True and state._world_locked is False, ack)

# Reset and test single undo/redo of a multi-object exec phase
reset_empty()
r = run(
    "exec_script",
    label="undoable phase",
    code="""
for nm, x in (('U1', -0.3), ('U2', 0.3)):
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.2); me = bpy.data.meshes.new(nm); bm.to_mesh(me); bm.free()
    o = bpy.data.objects.new(nm, me); o.location = (x, 0, 0.1); bpy.context.scene.collection.objects.link(o)
""",
)
ru = run("undo_steps", steps=1)
check("undo(1) reverts whole exec phase", ru.get("verified") is True and "U1" not in bpy.data.objects and "U2" not in bpy.data.objects, ru)
rr = run("redo_steps", steps=1)
check("redo(1) restores whole exec phase", rr.get("verified") is True and "U1" in bpy.data.objects and "U2" in bpy.data.objects, rr)

print("== 4. validate: signed-volume normals + open backdrop + B20 intent tripwire ==")
reset_empty()
run(
    "exec_script",
    label="normals and backdrop",
    code="""
# Open curved studio backdrop (must NOT flag inverted_normals!)
bm = bmesh.new()
verts_grid = []
for iy in range(6):
    y = -1.0 + iy * 0.4
    z = 0.0 if iy < 3 else (iy - 2) * 0.25
    row = [bm.verts.new((x, y, z)) for x in (-1.0, 0.0, 1.0)]
    verts_grid.append(row)
for iy in range(5):
    for ix in range(2):
        bm.faces.new((verts_grid[iy][ix], verts_grid[iy][ix+1], verts_grid[iy+1][ix+1], verts_grid[iy+1][ix]))
me = bpy.data.meshes.new('Backdrop'); bm.to_mesh(me); bm.free()
bd = bpy.data.objects.new('Backdrop', me); bpy.context.scene.collection.objects.link(bd)

# Closed cube with flipped normals (MUST flag inverted_normals!)
bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.2)
bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
me = bpy.data.meshes.new('FlippedBox'); bm.to_mesh(me); bm.free()
fb = bpy.data.objects.new('FlippedBox', me); fb.location = (0, 0, 0.1); bpy.context.scene.collection.objects.link(fb)

# Two overlapping cubes for B20 intent tripwire
for nm, x in (('ClipA', 0.6), ('ClipB', 0.65)):
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.2); me = bpy.data.meshes.new(nm); bm.to_mesh(me); bm.free()
    o = bpy.data.objects.new(nm, me); o.location = (x, 0, 0.1); bpy.context.scene.collection.objects.link(o)
""",
)
vr = run("validate_run")
checks = {(f["check"], f.get("object")) for f in vr.get("intent_free", [])}
check("open backdrop NOT flagged inverted_normals", ("inverted_normals", "Backdrop") not in checks, checks)
check("closed FlippedBox IS flagged inverted_normals", ("inverted_normals", "FlippedBox") in checks, checks)

# Declare clipping intent and confirm it holds (no false VANISHED flicker!)
ex = run("validate_expect", a="ClipA", b="ClipB", check="clipping", reason="intentional overlap test")
check("expect registered", ex.get("success") is True, ex)
vr2 = run("validate_run")
check("declared clip holds (no VANISHED flicker)", len(vr2["clipping"]["vanished"]) == 0, vr2["clipping"])
# Separate ClipB and confirm VANISHED DOES fire!
bpy.data.objects["ClipB"].location.x = 1.5
vr3 = run("validate_run")
check("separated clip fires VANISHED", len(vr3["clipping"]["vanished"]) == 1, vr3["clipping"])

print("== 5. quality: quad vs triangle soup, poles, scale, UV, GN instances ==")
reset_empty()
run(
    "exec_script",
    label="quality test meshes",
    code="""
# Clean 100% quad torus with UVs + GN scatter from excluded collection
bpy.ops.mesh.primitive_torus_add(major_segments=24, minor_segments=12, major_radius=0.2, minor_radius=0.06, location=(0, 0, 0.06))
tor = bpy.context.active_object; tor.name = 'CleanTorus'
bb.ensure_material('TorusMat')[0]
tor.data.materials.append(bpy.data.materials['TorusMat'])

# Triangulated soup sphere with non-uniform scale
bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=10, radius=0.1, location=(0.6, 0, 0.1))
soup = bpy.context.active_object; soup.name = 'TriSoup'
soup.scale = (1.5, 0.7, 1.0)
bm = bmesh.new(); bm.from_mesh(soup.data); bmesh.ops.triangulate(bm, faces=bm.faces[:]); bm.to_mesh(soup.data); bm.free()

# Prototype collection + GN scatter on CleanTorus
pcol = bpy.data.collections.new('SprinkleProtos')
bpy.context.scene.collection.children.link(pcol)
bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.01); me = bpy.data.meshes.new('ProtoBox'); bm.to_mesh(me); bm.free()
proto = bpy.data.objects.new('ProtoBox', me); pcol.objects.link(proto)
bb.hide_collection('SprinkleProtos', True)

ng = bpy.data.node_groups.new('TestScatter', 'GeometryNodeTree')
ng.interface.new_socket('Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
ng.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
ns, ls = ng.nodes, ng.links
gin = ns.new('NodeGroupInput'); gout = ns.new('NodeGroupOutput')
dist = ns.new('GeometryNodeDistributePointsOnFaces'); dist.inputs['Density'].default_value = 300.0
cinfo = ns.new('GeometryNodeCollectionInfo'); cinfo.inputs['Collection'].default_value = pcol; cinfo.transform_space = 'RELATIVE'
iop = ns.new('GeometryNodeInstanceOnPoints'); iop.inputs['Pick Instance'].default_value = True
join = ns.new('GeometryNodeJoinGeometry')
ls.new(gin.outputs[0], dist.inputs['Mesh'])
ls.new(dist.outputs['Points'], iop.inputs['Points'])
ls.new(cinfo.outputs['Instances'], iop.inputs['Instance'])
ls.new(gin.outputs[0], join.inputs['Geometry'])
ls.new(iop.outputs['Instances'], join.inputs['Geometry'])
ls.new(join.outputs['Geometry'], gout.inputs[0])
mod = tor.modifiers.new('Scatter', 'NODES'); mod.node_group = ng
""",
)
qr = run("quality_report")
by_name = {r["object"]: r for r in qr.get("reports", [])}
check("CleanTorus is 100% quads", by_name["CleanTorus"]["quad_pct"] == 100.0, by_name["CleanTorus"])
check("CleanTorus GN instances > 0 even with excluded collection", by_name["CleanTorus"]["gn_instances"] > 0, by_name["CleanTorus"]["gn_instances"])
check("TriSoup flagged triangle-heavy", any("triangle-heavy" in s for s in by_name["TriSoup"]["issues"]), by_name["TriSoup"]["issues"])
check("TriSoup flagged non-uniform scale", by_name["TriSoup"]["non_uniform_scale"] is True, by_name["TriSoup"])

# New v2.0.0 quality checks: zero-output GN, unlinked Material Output, no tiny-cube pole noise, clip region hint
run(
    "exec_script",
    label="quality sanity extras",
    code="""
# Tiny beveled cube (must NOT trigger high-valence pole false positive)
bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.05)
bmesh.ops.bevel(bm, geom=bm.edges[:], offset=0.004, segments=2, affect='EDGES', clamp_overlap=True)
me = bpy.data.meshes.new('SmallBevel'); bm.to_mesh(me); bm.free()
sb = bpy.data.objects.new('SmallBevel', me); sb.location = (-0.6, 0, 0.025)
bpy.context.scene.collection.objects.link(sb)

# Empty GN modifier (0 geometry/instances)
bm = bmesh.new(); me = bpy.data.meshes.new('EmptyGN'); bm.to_mesh(me); bm.free()
eg = bpy.data.objects.new('EmptyGN', me); eg.location = (-0.9, 0, 0.0)
bpy.context.scene.collection.objects.link(eg)
gn_m = eg.modifiers.new('BrokenGN', 'NODES')
gn_m.node_group = bpy.data.node_groups.new('EmptyTree', 'GeometryNodeTree')

# Unlinked Material Output
bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.1); me = bpy.data.meshes.new('BlackMatBox'); bm.to_mesh(me); bm.free()
bm_o = bpy.data.objects.new('BlackMatBox', me); bm_o.location = (-1.2, 0, 0.05)
bpy.context.scene.collection.objects.link(bm_o)
m_bad = bpy.data.materials.new('UnlinkedMat')
if m_bad.node_tree is None: m_bad.use_nodes = True
for l in list(m_bad.node_tree.links): m_bad.node_tree.links.remove(l)
bm_o.data.materials.append(m_bad)
""",
)
qr2 = run("quality_report", targets="SmallBevel,EmptyGN,BlackMatBox")
by2 = {r["object"]: r for r in qr2.get("reports", [])}
check("SmallBevel no false-positive pole warning", not any("high-valence" in s for s in by2["SmallBevel"]["issues"]), by2["SmallBevel"]["issues"])
check("EmptyGN flagged zero output", any("produced 0 geometry" in s for s in by2["EmptyGN"]["issues"]), by2["EmptyGN"]["issues"])
check("BlackMatBox flagged unlinked Surface", any("unlinked Surface" in s for s in by2["BlackMatBox"]["issues"]), by2["BlackMatBox"]["issues"])

# Clip region hint check
run(
    "exec_script",
    label="clip region test",
    code="""
for nm, x in (('RegA', 1.2), ('RegB', 1.32)):
    bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.2); me = bpy.data.meshes.new(nm); bm.to_mesh(me); bm.free()
    o = bpy.data.objects.new(nm, me); o.location = (x, 0, 0.1); bpy.context.scene.collection.objects.link(o)
""",
)
vreg = run("validate_run", targets="RegA,RegB")
new_clips = vreg.get("clipping", {}).get("new", [])
check("clipping finding includes region hint", bool(new_clips) and all(c.get("region") for c in new_clips) and " at " in new_clips[0].get("message", ""), new_clips)

tree = run("get_scene_tree")
check("scene tree shows [EXCL] on SprinkleProtos", "[EXCL]" in tree.get("tree", ""), tree.get("tree"))
check("scene tree shows GN inst count (G240)", "GN inst" in tree.get("tree", ""), tree.get("tree"))

print("== 6. feel resting on concave dish + curved backdrop ==")
reset_empty()
run(
    "exec_script",
    label="dish resting setup",
    code="""
# Curved studio backdrop rising behind dish
bm = bmesh.new()
rows = []
for iy in range(8):
    y = -0.6 + iy * 0.2
    z = 0.0 if iy < 5 else (iy - 4) * 0.12
    rows.append([bm.verts.new((x, y, z)) for x in (-0.8, 0.8)])
for iy in range(7):
    bm.faces.new((rows[iy][0], rows[iy][1], rows[iy+1][1], rows[iy+1][0]))
me = bpy.data.meshes.new('Backdrop'); bm.to_mesh(me); bm.free()
bpy.context.scene.collection.objects.link(bpy.data.objects.new('Backdrop', me))

# Tapered concave dish sitting on z=0
bm = bmesh.new()
segs = 32
prof = [(0.0, 0.0), (0.10, 0.0), (0.16, 0.025), (0.17, 0.028), (0.155, 0.032), (0.10, 0.008), (0.0, 0.008)]
rings = []
for r, z in prof:
    if r == 0.0:
        rings.append([bm.verts.new((0, 0, z))])
    else:
        rings.append([bm.verts.new((r * math.cos(2*math.pi*i/segs), r * math.sin(2*math.pi*i/segs), z)) for i in range(segs)])
for k in range(len(rings)-1):
    a, b = rings[k], rings[k+1]
    if len(a) == 1:
        for i in range(segs): bm.faces.new((a[0], b[(i+1)%segs], b[i]))
    elif len(b) == 1:
        for i in range(segs): bm.faces.new((a[i], a[(i+1)%segs], b[0]))
    else:
        for i in range(segs): bm.faces.new((a[i], a[(i+1)%segs], b[(i+1)%segs], b[i]))
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
me = bpy.data.meshes.new('Dish'); bm.to_mesh(me); bm.free()
dish = bpy.data.objects.new('Dish', me); bpy.context.scene.collection.objects.link(dish)

# Torus seated directly onto the concave Dish floor via bb.rest_on
bpy.ops.mesh.primitive_torus_add(major_radius=0.055, minor_radius=0.022, major_segments=32, minor_segments=16)
donut = bpy.context.active_object; donut.name = 'Donut'
bb.rest_on(donut, target='Dish')
""",
)
rest = run("check_resting", targets="Donut,Dish")
by_obj = {r["object"]: r for r in rest.get("resting", [])}
check("Dish rests on Backdrop with contacts > 0", by_obj["Dish"]["support"] == "Backdrop" and by_obj["Dish"]["contacts"] > 0, by_obj["Dish"])
check("Donut rests on Dish (not hijacked by Backdrop)", by_obj["Donut"]["support"] == "Dish", by_obj["Donut"])
check("Donut has contacts > 0 and ~0mm clearance", by_obj["Donut"]["contacts"] > 0 and abs(by_obj["Donut"]["clearance_mm"]) <= 1.5, by_obj["Donut"])

print("== 7. lod window open + inspect rig fit=True + turnaround sheets ==")
li = run("lod_init", target="Donut", levels=1)
check("lod_init on Donut succeeded", li.get("success") is True, li)
lo = run("lod_open", target="Donut", level=0)
check("lod_open opened", lo.get("success") is True and lo.get("n_verts", 0) > 0, lo)

# Rig an 85mm camera with fit=True on Dish + Donut
cd = bpy.data.cameras.new("HeroCam")
cd.lens = 85.0
co = bpy.data.objects.new("HeroCam", cd)
bpy.context.scene.collection.objects.link(co)
bpy.context.scene.camera = co
rig = run("rig_around", rig="HeroCam", subject="Dish,Donut", azimuth=35, elevation=28, fit=True, fill=0.72)
fr = run("check_framing", targets="Dish,Donut", camera="HeroCam")
max_cov = max(max(f["frame_pct"]) for f in fr["framing"])
any_clip = any(bool(f["clipped"]) for f in fr["framing"])
check("rig fit=True frames 85mm cleanly (no clip, tight fill)", (not any_clip) and 45.0 <= max_cov <= 95.0, (rig.get("distance"), fr["framing"]))

# Turnaround sheets (clay, wireframe, shaded) + leak check
objs_before = set(bpy.data.objects.keys())
mats_before = set(bpy.data.materials.keys())
for style, wb in (("clay", None), ("wireframe", "cage"), ("wireframe", "evaluated"), ("shaded", None)):
    suffix = f"{style}_{wb}" if wb else style
    out_png = os.path.join(OUT_DIR, f"_e2e_ta_{suffix}.png")
    kw = {"style": style, "targets": "Dish,Donut", "tile_size": 256, "samples": 8, "filepath": out_png}
    if wb:
        kw["wireframe_basis"] = wb
    tr = run("turnaround_sheet", **kw)
    check(f"turnaround {suffix} succeeded", tr.get("success") is True and os.path.isfile(out_png) and tr.get("bytes", 0) > 2000, tr)
    check(f"turnaround {suffix} resolution 516x516", tr.get("resolution") == [516, 516], tr.get("resolution"))
    if wb:
        check(f"turnaround {suffix} reports wireframe_basis={wb}", tr.get("wireframe_basis") == wb, tr)
check("no leaked temp objects after turnarounds", set(bpy.data.objects.keys()) == objs_before, set(bpy.data.objects.keys()) - objs_before)
check("no leaked temp materials after turnarounds", set(bpy.data.materials.keys()) == mats_before, set(bpy.data.materials.keys()) - mats_before)
check("no leaked _BB_QuadWire modifiers", all("_BB_QuadWire" not in [m.name for m in o.modifiers] for o in bpy.data.objects))

print("== 8. file: save + export glb + import roundtrip ==")
glb_path = os.path.join(OUT_DIR, "_e2e_export.glb")
ex_r = run("export_mesh", path=glb_path, targets="Donut")
check("export glb succeeded", ex_r.get("success") is True and os.path.isfile(glb_path) and ex_r.get("bytes", 0) > 500, ex_r)
blend_path = os.path.join(OUT_DIR, "_e2e_save.blend")
sv_r = run("save_design", path=blend_path)
check("save .blend succeeded", sv_r.get("success") is True and os.path.isfile(blend_path), sv_r)

reset_empty()
im_r = run("import_mesh", path=glb_path)
check("import glb succeeded", im_r.get("success") is True and len(im_r.get("meshes", [])) >= 1, im_r)

print("== 9. deep scene op=inspect + bb.inspect_object/material + multi-bpy.ops undo ==")
reset_empty()
r_insp_setup = run(
    "exec_script",
    label="inspectable hero",
    code="""
bpy.ops.mesh.primitive_cube_add(size=0.3, location=(0, 0, 0.15))
obj = bpy.context.active_object
obj.name = 'InspectCube'
# Modifiers: Subsurf + GN
ss = obj.modifiers.new('Subsurf', 'SUBSURF'); ss.levels = 2; ss.render_levels = 3
ng = bpy.data.node_groups.new('InspectGN', 'GeometryNodeTree')
ng.interface.new_socket('Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
ng.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
gin = ng.nodes.new('NodeGroupInput'); gout = ng.nodes.new('NodeGroupOutput')
ng.links.new(gin.outputs[0], gout.inputs[0])
gn = obj.modifiers.new('PassGN', 'NODES'); gn.node_group = ng
# Procedural material with node chain
mat, bsdf, nodes, links = bb.ensure_material('InspMat', roughness=0.25, metallic=0.1)
tc = nodes.new('ShaderNodeTexCoord')
ns = nodes.new('ShaderNodeTexNoise'); ns.inputs['Scale'].default_value = 42.0
rmp = nodes.new('ShaderNodeValToRGB')
links.new(tc.outputs['Object'], ns.inputs['Vector'])
links.new(ns.outputs['Fac'], rmp.inputs['Fac'])
links.new(rmp.outputs['Color'], bsdf.inputs['Base Color'])
obj.data.materials.append(mat)
# Vertex group + shape key
vg = obj.vertex_groups.new(name='TopVerts')
vg.add([0, 1, 2, 3], 0.75, 'REPLACE')
obj.shape_key_add(name='Basis')
sk = obj.shape_key_add(name='Lift'); sk.value = 0.4
# Call bb.inspect_object & bb.inspect_material directly inside exec
d_obj = bb.inspect_object(obj)
d_mat = bb.inspect_material('InspMat')
assert d_obj['success'] and d_mat['surface_linked']
print('BB_INSPECT_OK', d_mat['bsdf']['base_color'])
""",
)
check("exec ran bb.inspect_object/material", r_insp_setup.get("success") and "BB_INSPECT_OK" in (r_insp_setup.get("stdout") or ""), r_insp_setup)
ins = run("inspect_object", target="InspectCube")
check("inspect_object reports modifiers", len(ins.get("modifiers", [])) == 2, ins.get("modifiers"))
check("inspect_object traces shader chain", "ValToRGB" in str(ins.get("materials", [{}])[0].get("bsdf", {}).get("base_color", "")), ins.get("materials"))
check("inspect_object reports vgroup weights", ins.get("vertex_groups", [{}])[0].get("vert_count") == 4, ins.get("vertex_groups"))
check("inspect_object reports shape keys", len(ins.get("shape_keys", [])) == 2, ins.get("shape_keys"))
check("inspect_object reports UV layers", len(ins.get("uv_layers", [])) >= 1, ins.get("uv_layers"))

# Multi-bpy.ops + bmesh mixed phase: undo/redo convergence
r_mix = run(
    "exec_script",
    label="mixed ops phase",
    code="""
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.1, location=(0.5, 0, 0.1))
bpy.context.active_object.name = 'MixSphere'
bpy.ops.mesh.primitive_cylinder_add(radius=0.05, depth=0.2, location=(-0.5, 0, 0.1))
bpy.context.active_object.name = 'MixCyl'
bm = bmesh.new(); bmesh.ops.create_cube(bm, size=0.1); me = bpy.data.meshes.new('MixBM'); bm.to_mesh(me); bm.free()
o = bpy.data.objects.new('MixBM', me); o.location = (0, 0.5, 0.05); bpy.context.scene.collection.objects.link(o)
""",
)
check("mixed phase created all 3", set(r_mix.get("created") or []) == {"MixSphere", "MixCyl", "MixBM"}, r_mix.get("created"))
ru_m = run("undo_steps", steps=1)
check("single undo reverts mixed multi-ops phase", ru_m.get("verified") is True and "MixSphere" not in bpy.data.objects and "MixCyl" not in bpy.data.objects and "MixBM" not in bpy.data.objects, ru_m)
rr_m = run("redo_steps", steps=1)
check("single redo restores mixed multi-ops phase", rr_m.get("verified") is True and "MixSphere" in bpy.data.objects and "MixCyl" in bpy.data.objects and "MixBM" in bpy.data.objects, rr_m)

# Cleanup scratch E2E artifacts
for p in (tmp_py, glb_path, blend_path) + tuple(os.path.join(OUT_DIR, f"_e2e_ta_{s}.png") for s in ("clay", "wireframe_cage", "wireframe_evaluated", "shaded")):
    try:
        os.remove(p)
    except OSError:
        pass

print(f"\nSUMMARY: {passed} passed, {len(failures)} failed")
if failures:
    for lbl, det in failures:
        print(f"  FAILED: {lbl} -> {det}")
    sys.exit(1)
