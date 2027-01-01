# Blender Buttons — Guidance for LLMs

## Continuous Mesh Loop (`lod` — Multiresolution Local-Frame Authoring)

1. **Bootstrap LOD 0 cleanly:** Create a subdivided base cage (`lod op=create_box`) + grow branching parts (`lod op=branch` with `inset`, `segments`, and `tag_name`), generate from a 1D bone graph (`lod op=from_skeleton`), or promote any `bmesh` cage (`lod op=init levels=2`).
2. **Work at every LOD in ~15–60 vert local-frame windows (`lod op=open` / `zoom` / `up`):**
   - Select by semantic region (`region="index"`), junction seam (`seam="thumb,palm"`), or explicit faces (`faces="4,5"`).
   - Every window reports vertices in **true millimeters** inside a deterministic local frame (`auto-protrusion` for limbs/fingers, `auto-patch` with `+Z` outward normal for surface patches and seams).
   - Call `lod op=view` to inspect a 2×2 sheet highlighting the active patch in coral-amber over neutral clay with quad wireframe and RGB local axes (`+X` red, `+Y` green, `+Z` blue).
3. **Edit at any LOD — finer details follow along (`lod op=edit`):**
   - Use `set_coords`, `delta`, `push` (along outward normal), `translate`/`scale`/`rotate_deg` (with border falloff), and `smooth_iters`.
   - Every finer level stores tangent-frame offsets relative to its smooth subdivided parent, so coarse edits carry all finer detail smoothly with zero T-junctions and zero discarded work.

## Phased Scripting Loop (`exec`)

1. **Block out clean quads (`exec`):** Author primary silhouettes with `bmesh`, `bb.lod.*`, Subdivision Surface, Mirror, and Solidify. Keep base cages low-poly and quad-dominant.
2. **Read the receipt (`validate` + `feel`):** Every `exec` reports exact `created`/`touched`/`deleted`, scoped structural validation (with region hints on clips), and topology/UV/GN/shader quality warnings. Use `feel op=resting` and `feel op=contacts` for exact grounding and clearance.
3. **Inspect visually (`inspect op=turnaround`):**
   - `style="clay"` — proportions, silhouette, grounding under neutral 3-point light.
   - `style="wireframe" wireframe_basis="cage"` — **control-cage quad loops** (default, disables Subsurf/Multires temporarily). Pass `wireframe_basis="evaluated"` to inspect post-Subsurf density.
   - `style="shaded"` — materials, roughness breakup, lighting.
   - Returns both a compact text summary and an inline MCP `Image` by default (`return_image=True`).
4. **Iterate with safety:** Use `dry_run=True` to preview diffs/validation without mutating, `strict=True` to auto-rollback on structural failures, and `history op=undo` to revert an entire `exec` phase in one step.

## `bb` Helpers Inside `exec`

- `bb.bbox(obj)`, `bb.eval_bbox(obj)` — return 6-tuple `(xmin, ymin, zmin, xmax, ymax, zmax)`; instance-aware for Collection Instances.
- `bb.center(obj, evaluated=True)` — returns `(cx, cy, cz)`.
- `bb.inspect_object(obj=None)`, `bb.inspect_material(mat)` — deep modifier, shader graph trace, vertex group, UV, and shape-key inspection (plus instanced mesh/tri counts for Collection Instances).
- `bb.import_asset(path, name="", collection="", normalize=True, place=True, loc=(0,0,0), rot_deg=(0,0,0), scale=1.0, reuse=True)` — imports `.usd`/`.usda`/`.usdc`/`.glb`/`.gltf`/`.fbx`/`.obj`/`.stl` into an isolated, bottom-center-normalized `_BB_Prototypes/Proto_<name>` collection and optionally places a Collection Instance.
- `bb.place_instance(proto, name="", collection="", loc=(0,0,0), rot_deg=(0,0,0), scale=1.0)` — places a zero-copy Collection Instance referencing an existing prototype collection.
- `bb.selection(max_dist=5.0)` — reads live viewport selection with instance-aware bounds and 6-way cardinal raycast distances.
- `bb.snap_flush(targets=None, direction="auto", offset=0.002, grid=3)` — 9-point raycast flush snap against walls/floors (stops on proud trim bars to avoid clipping).
- `bb.rest_on(obj, target=None, z=None, offset=0.0)` — BVH downward-raycast grounding across evaluated vertices or Collection Instances (`target=None, z=None` casts onto the actual surface below).
- `bb.snap_to_surface(obj, target, direction=(0, 0, -1), offset=0.0)`
- `bb.vram_audit()`, `bb.dedup_images()` — estimate raw RGBA texture VRAM/duplicate count and deduplicate file-backed `bpy.data.images`.
- `bb.hide_collection(name, hide=True)` — hides prototype collections via `layer_collection.exclude` so GN `Collection Info` stays populated in the viewport.
- `bb.ensure_material(name, base_color=None, roughness=None, metallic=None)` — returns `(mat, bsdf, nodes, links)` with no Blender 5.3 deprecation warnings.
- `bb.socket(node, name, sock_type=None, is_output=False)` — resolves duplicate socket names on `ShaderNodeMix` / `FunctionNodeCompare`.
- `bb.set_cycles_gpu(samples=64, denoise=True, view_transform='AgX', look='AgX - Medium High Contrast', exposure=0.0, texture_limit=None)`
- `bb.feel(op, **kwargs)`, `bb.validate(targets=None)`, `bb.quality(targets=None)`, `bb.handle(name)`, `bb.handles()`, `bb.expect(a, b="", reason="", check="clipping")`

## Scene Assembly Workflow

1. Import external assets with `file op=import_asset` (USD/GLB/FBX/OBJ/STL) — prototypes stay isolated under `_BB_Prototypes` and bottom-center normalized.
2. Inspect facing axes and scale before placing using `inspect op=calibrate` (renders isolated tiles with `+X` red / `+Y` green axis bars).
3. Place copies with `file op=place_instance` and refine interactively using `scene op=selection` (to read what the user clicked) + `scene op=snap` (9-point flush snap).
4. Before heavy Cycles renders, run `scene op=vram` + `scene op=dedup_images`, pass `texture_limit='2048'`, and save with `file op=save pack=False`.

## Blender 5.x API Notes

- Render engines: `CYCLES` (prefer `bb.set_cycles_gpu()`) or `BLENDER_EEVEE` (never `BLENDER_EEVEE_NEXT`).
- Geometry Nodes: group input/output nodes are `NodeGroupInput` and `NodeGroupOutput`.
- Never set `hide_viewport=True` on Geometry Nodes prototype collections — use `bb.hide_collection()` or `scene op=visibility`.
- Avoid unconditional `mat.use_nodes = True` — use `bb.ensure_material()`.
