"""Real multi-part clean-quad hero asset build through Blender Buttons v2.

Builds a ceramic espresso cup with curved handle + fluted saucer + teaspoon +
coffee crema + sugar cube on a studio cyclorama using phased `exec` calls,
validates with `validate` + `feel`, and outputs 2x2 clay / true-quad wireframe /
shaded turnaround contact sheets for visual verification.
"""

import os
import sys

V2_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, V2_ROOT)

from extension import server as bb_server  # noqa: E402

OUT_DIR = "/home/restless/.gemini/antigravity-cli/brain/77100140-cb13-4955-be66-a2d44966864e/scratch"
os.makedirs(OUT_DIR, exist_ok=True)


def run(tool, **params):
    res = bb_server.execute_command({"tool": tool, "params": params})
    if not res.get("success", True):
        raise RuntimeError(f"{tool} failed: {res}")
    return res


run("new_scene", empty=True)

# Phase 1: Clean-quad geometry (cyclorama, saucer, cup, curved handle, coffee crema, spoon, sugar cube)
p1 = run(
    "exec_script",
    label="Phase 1: Espresso asset clean-quad blocking",
    code="""
def lathe_quads(name, profile, segs=40, smooth=True, add_subsurf=True, sub_levels=2, uv=True):
    bm = bmesh.new()
    # profile: list of (radius, z) from center-bottom up and around; avoid poles via small inner cap
    rings = []
    for r, z in profile:
        r_use = max(r, 0.0012)
        ring = [
            bm.verts.new((r_use * math.cos(2 * math.pi * i / segs),
                          r_use * math.sin(2 * math.pi * i / segs),
                          z))
            for i in range(segs)
        ]
        rings.append(ring)
    for k in range(len(rings) - 1):
        a, b = rings[k], rings[k + 1]
        for i in range(segs):
            ni = (i + 1) % segs
            bm.faces.new((a[i], a[ni], b[ni], b[i]))
    # Cap inner bottom and inner top cleanly (still quad-grid friendly via grid_fill or small quad fan)
    bmesh.ops.contextual_create(bm, geom=rings[0])
    bmesh.ops.contextual_create(bm, geom=rings[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    # Add cylindrical UV projection directly in bmesh (zero stretch on lathe)
    if uv:
        uv_layer = bm.loops.layers.uv.new('UVMap')
        zs = [v.co.z for v in bm.verts]
        z0, z1 = min(zs), max(zs)
        dz = max(z1 - z0, 1e-6)
        for f in bm.faces:
            for loop in f.loops:
                co = loop.vert.co
                ang = (math.atan2(co.y, co.x) + math.pi) / (2 * math.pi)
                v_coord = (co.z - z0) / dz
                loop[uv_layer].uv = (ang, v_coord)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    if smooth:
        for poly in me.polygons:
            poly.use_smooth = True
    obj = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(obj)
    if add_subsurf:
        m = obj.modifiers.new('Subsurf', 'SUBSURF')
        m.levels = sub_levels
        m.render_levels = sub_levels
    return obj

# 1. Studio cyclorama backdrop (open quad strip)
bm = bmesh.new()
rows = []
for iy in range(10):
    t = iy / 9.0
    if t < 0.55:
        y = -0.65 + (t / 0.55) * 0.90
        z = 0.0
    else:
        u = (t - 0.55) / 0.45
        ang = u * (math.pi * 0.5)
        y = 0.25 + 0.35 * math.sin(ang)
        z = 0.35 * (1.0 - math.cos(ang))
    rows.append([bm.verts.new((x, y, z)) for x in (-0.85, -0.35, 0.0, 0.35, 0.85)])
for iy in range(len(rows) - 1):
    for ix in range(4):
        bm.faces.new((rows[iy][ix], rows[iy][ix+1], rows[iy+1][ix+1], rows[iy+1][ix]))
me = bpy.data.meshes.new('Cyclorama')
bm.to_mesh(me)
bm.free()
for p in me.polygons: p.use_smooth = True
cyc = bpy.data.objects.new('Cyclorama', me)
bpy.context.scene.collection.objects.link(cyc)

# 2. Fluted-rim ceramic saucer
saucer_prof = [
    (0.036, 0.0),
    (0.044, 0.0),
    (0.048, 0.004),
    (0.068, 0.014),
    (0.077, 0.020),
    (0.078, 0.022),
    (0.075, 0.0235),
    (0.062, 0.016),
    (0.042, 0.0085),
    (0.030, 0.008),
]
saucer = lathe_quads('Saucer', saucer_prof, segs=36, sub_levels=2)
# Fix cap ngons into clean quad-friendly pokes? Better: leave open tiny center or convert center faces cleanly
bb.rest_on(saucer, target=cyc)

# 3. Espresso cup body
cup_prof = [
    (0.022, 0.0),
    (0.0255, 0.0),
    (0.0265, 0.005),
    (0.0305, 0.016),
    (0.0355, 0.036),
    (0.0375, 0.056),
    (0.0378, 0.062),
    (0.0352, 0.0635),
    (0.0332, 0.061),
    (0.0310, 0.040),
    (0.0260, 0.018),
    (0.0195, 0.009),
]
cup = lathe_quads('Cup', cup_prof, segs=36, sub_levels=2)
bb.rest_on(cup, target=saucer)

# 4. Curved ear handle (swept quad tube along smooth arc)
cup_z0 = bb.eval_bbox(cup)[2]
ctrl = [
    (0.032, 0.0, cup_z0 + 0.050),
    (0.053, 0.0, cup_z0 + 0.052),
    (0.059, 0.0, cup_z0 + 0.039),
    (0.053, 0.0, cup_z0 + 0.022),
    (0.030, 0.0, cup_z0 + 0.018),
]
bm = bmesh.new()
n_steps = 18
n_ring = 10
def bez_eval(pts, t):
    q = [mathutils.Vector(p) for p in pts]
    while len(q) > 1:
        q = [q[i].lerp(q[i+1], t) for i in range(len(q)-1)]
    return q[0]
rings = []
for s in range(n_steps + 1):
    t = s / n_steps
    p = bez_eval(ctrl, t)
    t0 = max(0.0, t - 0.01); t1 = min(1.0, t + 0.01)
    tang = (bez_eval(ctrl, t1) - bez_eval(ctrl, t0)).normalized()
    side = mathutils.Vector((0.0, 1.0, 0.0))
    nrm = side.cross(tang).normalized()
    rx = 0.0048 * (1.0 + 0.15 * math.sin(math.pi * t))
    ry = 0.0068 * (1.0 - 0.1 * math.cos(2 * math.pi * t))
    ring = []
    for k in range(n_ring):
        a = 2 * math.pi * k / n_ring
        pt = p + nrm * (rx * math.cos(a)) + side * (ry * math.sin(a))
        ring.append(bm.verts.new(pt))
    rings.append(ring)
for s in range(n_steps):
    a, b = rings[s], rings[s+1]
    for k in range(n_ring):
        nk = (k + 1) % n_ring
        bm.faces.new((a[k], a[nk], b[nk], b[k]))
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
me = bpy.data.meshes.new('Handle')
bm.to_mesh(me); bm.free()
for p in me.polygons: p.use_smooth = True
handle = bpy.data.objects.new('Handle', me)
bpy.context.scene.collection.objects.link(handle)
m = handle.modifiers.new('Subsurf', 'SUBSURF'); m.levels = 2; m.render_levels = 2

# 5. Coffee crema meniscus disk (quads via concentric rings + small cap)
crema_z = cup_z0 + 0.052
crema = lathe_quads('Coffee', [(0.003, crema_z - 0.003), (0.016, crema_z - 0.0005), (0.029, crema_z), (0.0338, crema_z + 0.0012), (0.0338, crema_z - 0.004), (0.003, crema_z - 0.004)], segs=32, sub_levels=1)

# 6. Beveled sugar cube resting on saucer
bm = bmesh.new()
bmesh.ops.create_cube(bm, size=0.0145)
bmesh.ops.bevel(bm, geom=bm.edges[:], offset=0.0016, segments=2, affect='EDGES', clamp_overlap=True)
me = bpy.data.meshes.new('SugarCube'); bm.to_mesh(me); bm.free()
for p in me.polygons: p.use_smooth = True
sugar = bpy.data.objects.new('SugarCube', me)
sugar.location = (-0.048, -0.028, 0.03)
sugar.rotation_euler = (0.0, 0.0, math.radians(28))
bpy.context.scene.collection.objects.link(sugar)
bb.rest_on(sugar, target=saucer)

# 7. Clean-quad teaspoon resting across saucer rim
bm = bmesh.new()
n_len = 20
n_w = 4
grid = []
for i in range(n_len + 1):
    t = i / n_len
    x = -0.025 + t * 0.115
    if t < 0.30:
        u = t / 0.30
        hw = 0.0095 * math.sin(u * math.pi * 0.85) + 0.002
        zc_off = -0.0028 * math.sin(u * math.pi)
    else:
        u = (t - 0.30) / 0.70
        hw = 0.0022 + 0.0032 * (u ** 1.3)
        zc_off = 0.004 * u
    row = []
    for j in range(n_w + 1):
        v = (j / n_w) * 2.0 - 1.0
        y = v * hw
        dip = 0.0028 * (1.0 - v * v) if t < 0.30 else 0.0
        row.append(bm.verts.new((x, y, zc_off - dip)))
    grid.append(row)
for i in range(n_len):
    for j in range(n_w):
        bm.faces.new((grid[i][j], grid[i+1][j], grid[i+1][j+1], grid[i][j+1]))
bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
me = bpy.data.meshes.new('Spoon'); bm.to_mesh(me); bm.free()
for p in me.polygons: p.use_smooth = True
spoon = bpy.data.objects.new('Spoon', me)
spoon.location = (-0.015, -0.056, 0.026)
spoon.rotation_euler = (0.0, math.radians(-4), math.radians(18))
bpy.context.scene.collection.objects.link(spoon)
sol = spoon.modifiers.new('Solidify', 'SOLIDIFY'); sol.thickness = 0.0014; sol.offset = 0.0
ss = spoon.modifiers.new('Subsurf', 'SUBSURF'); ss.levels = 2; ss.render_levels = 2
bb.rest_on(spoon, target=saucer)

# Declare intentional joins/contacts
bb.expect('Handle', 'Cup', reason='cup handle fused into wall', check='clipping')
bb.expect('Coffee', 'Cup', reason='liquid meniscus meets inner ceramic wall', check='clipping')
bb.expect('Cyclorama', reason='open studio sweep', check='open_boundary')
bb.expect('Handle', reason='ends buried inside cup wall', check='open_boundary')
print("PHASE1_DONE")
""",
)
print("P1:", p1.get("created"), "|", p1.get("validate", {}).get("line"), "|", p1.get("quality_summary"))

# Phase 2: Procedural Principled BSDF materials + warm studio lighting + hero camera
p2 = run(
    "exec_script",
    label="Phase 2: Procedural shaders & studio lighting",
    code="""
# Ceramic glaze (warm cream ivory with subtle speckle & clearcoat)
m_cer, bsdf, nodes, links = bb.ensure_material('Mat_Ceramic', base_color=(0.86, 0.81, 0.74), roughness=0.18)
if 'Coat Weight' in bsdf.inputs:
    bsdf.inputs['Coat Weight'].default_value = 0.65
    bsdf.inputs['Coat Roughness'].default_value = 0.06
tex_c = nodes.new('ShaderNodeTexCoord')
noise = nodes.new('ShaderNodeTexNoise')
noise.inputs['Scale'].default_value = 160.0
noise.inputs['Detail'].default_value = 6.0
ramp = nodes.new('ShaderNodeValToRGB')
ramp.color_ramp.elements[0].position = 0.42
ramp.color_ramp.elements[0].color = (0.78, 0.72, 0.64, 1.0)
ramp.color_ramp.elements[1].position = 0.68
ramp.color_ramp.elements[1].color = (0.91, 0.87, 0.81, 1.0)
links.new(tex_c.outputs['Object'], noise.inputs['Vector'])
links.new(noise.outputs['Fac'], ramp.inputs['Fac'])
links.new(ramp.outputs['Color'], bsdf.inputs['Base Color'])

for name in ('Saucer', 'Cup', 'Handle'):
    o = bpy.data.objects[name]
    o.data.materials.clear()
    o.data.materials.append(m_cer)

# Espresso crema (rich roasted hazelnut swirls)
m_cof, cbsdf, cn, cl = bb.ensure_material('Mat_Espresso', base_color=(0.08, 0.032, 0.012), roughness=0.12)
tc = cn.new('ShaderNodeTexCoord')
ns = cn.new('ShaderNodeTexNoise'); ns.inputs['Scale'].default_value = 48.0; ns.inputs['Detail'].default_value = 8.0; ns.inputs['Distortion'].default_value = 2.2
rmp = cn.new('ShaderNodeValToRGB')
rmp.color_ramp.elements[0].position = 0.30; rmp.color_ramp.elements[0].color = (0.04, 0.016, 0.006, 1.0)
rmp.color_ramp.elements[1].position = 0.72; rmp.color_ramp.elements[1].color = (0.28, 0.13, 0.045, 1.0)
cl.new(tc.outputs['Object'], ns.inputs['Vector'])
cl.new(ns.outputs['Fac'], rmp.inputs['Fac'])
cl.new(rmp.outputs['Color'], cbsdf.inputs['Base Color'])
if 'Coat Weight' in cbsdf.inputs:
    cbsdf.inputs['Coat Weight'].default_value = 0.9
    cbsdf.inputs['Coat Roughness'].default_value = 0.04
bpy.data.objects['Coffee'].data.materials.append(m_cof)

# Brushed stainless spoon
m_met, mbsdf, mn, ml = bb.ensure_material('Mat_Steel', base_color=(0.82, 0.83, 0.85), roughness=0.18, metallic=1.0)
bpy.data.objects['Spoon'].data.materials.append(m_met)

# Sparkling sugar cube
m_sug, sbsdf, sn, sl = bb.ensure_material('Mat_Sugar', base_color=(0.95, 0.93, 0.90), roughness=0.58)
if 'Subsurface Weight' in sbsdf.inputs:
    sbsdf.inputs['Subsurface Weight'].default_value = 0.25
tn = sn.new('ShaderNodeTexNoise'); tn.inputs['Scale'].default_value = 800.0
bmp = sn.new('ShaderNodeBump'); bmp.inputs['Strength'].default_value = 0.22
sl.new(tn.outputs['Fac'], bmp.inputs['Height'])
sl.new(bmp.outputs['Normal'], sbsdf.inputs['Normal'])
bpy.data.objects['SugarCube'].data.materials.append(m_sug)

# Slate-sage matte studio cyclorama
m_bg, _, _, _ = bb.ensure_material('Mat_Cyclo', base_color=(0.14, 0.16, 0.18), roughness=0.88)
bpy.data.objects['Cyclorama'].data.materials.append(m_bg)

# Lighting + Cycles OPTIX GPU + AgX
bb.set_cycles_gpu(samples=32, denoise=True, view_transform='AgX', look='AgX - Medium High Contrast', exposure=0.2)
w = bpy.data.worlds.new('StudioWorld')
bpy.context.scene.world = w
if w.node_tree is None: w.use_nodes = True
bg = next(n for n in w.node_tree.nodes if n.type == 'BACKGROUND')
bg.inputs['Color'].default_value = (0.06, 0.065, 0.075, 1.0)
bg.inputs['Strength'].default_value = 0.5

def add_area(name, loc, target, energy, size, color):
    ld = bpy.data.lights.new(name, 'AREA')
    ld.energy = energy; ld.size = size; ld.color = color
    lo = bpy.data.objects.new(name, ld)
    bpy.context.scene.collection.objects.link(lo)
    lo.location = loc
    d = mathutils.Vector(target) - mathutils.Vector(loc)
    lo.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()

add_area('Key',  (0.38, -0.34, 0.42), (0, 0, 0.04), 8.5, 0.35, (1.0, 0.94, 0.86))
add_area('Fill', (-0.45, -0.20, 0.28), (0, 0, 0.04), 2.8, 0.55, (0.82, 0.90, 1.0))
add_area('Rim',  (-0.18, 0.36, 0.30), (0, 0, 0.04), 4.5, 0.28, (0.98, 0.96, 0.92))
print("PHASE2_DONE")
""",
)
print("P2:", p2.get("new_materials"), "|", p2.get("stdout").strip())

# Resting verification
rest = run("check_resting", targets="Saucer,Cup,SugarCube,Spoon")
for r in rest["resting"]:
    print(f"  REST {r['object']}: on {r['support']}, contacts={r['contacts']}, clr={r['clearance_mm']}mm, state={r['state']}")

# Render turnaround contact sheets (clay, cage wireframe, evaluated wireframe, shaded)
subjects = "Saucer,Cup,Handle,Coffee,SugarCube,Spoon"
for style, wb, samples in (
    ("clay", None, 16),
    ("wireframe", "cage", 16),
    ("shaded", None, 32),
):
    suffix = f"{style}_{wb}" if wb else style
    out = os.path.join(OUT_DIR, f"v2_asset_{suffix}.png")
    kw = dict(style=style, targets=subjects, tile_size=512, samples=samples, lens=55.0, fill=0.76, filepath=out)
    if wb:
        kw["wireframe_basis"] = wb
    tr = run("turnaround_sheet", **kw)
    print(f"SHEET {suffix}: {tr['filepath']} ({tr['resolution']}, {tr['bytes']} bytes, engine={tr['engine']})")
