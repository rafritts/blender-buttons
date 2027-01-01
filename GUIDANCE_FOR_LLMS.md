# Blender Buttons — Guidance for LLMs

## Continuous Mesh Loop (`lod` — Multiresolution Local-Frame Authoring)

1. **Build clean all-quad LOD 0 topology (zero raw-coordinate dead-reckoning):**
   - `lod op=loft`: asymmetric multi-station elliptical/pleated tubes (`rx_mm`, `ry_front_mm`, `ry_back_mm`, `pleat_count`, Coons all-quad caps).
   - `lod op=create_box`, `branch` (`inset`, `segments`, `roundness`, `mirror_x`), `inset`, `loop_cut`, `delete_faces`, `bridge` (single-object OR join+bridge two LOD objects into one watertight manifold).
   - `lod op=create_strand`: 3D curve-lofted tapered quad strands/ribbons (hair clumps, bangs, lashes, lapels) with `align_to_object`, `clearance_mm`, `mirror_x=True`, and automatic `root`/`mid`/`tip` surface pins.
   - `lod op=extract_shell`: solidified/offset/flared all-quad garment/armor shells extracted from any body region, `z_range_mm`, or oriented `plane_range` (`{origin_mm, axis, range_mm}`).
2. **Anchor landmarks & ground visually (`pin`, `measure`, `view`, `profile`, `loops`):**
   - Attach persistent barycentric landmarks (`lod op=pin action=set` with `{name: [x,y,z]}` or `mirror_x=True`, or `action=auto_strand` for `root`/`mid`/`tip`) — pins ride seamlessly across ALL L0..L4 edits!
   - Audit proportions & exact L/R symmetry with `lod op=measure` and `lod op=profile`, or render a 0H..7H turnaround grid via `inspect op=turnaround preset="proportions" grid_heads=True`.
   - Call `lod op=view annotate="verts+pins" context_objects="..."` to read exact occlusion-culled vertex IDs & landmarks straight off 3D close-ups — zero coordinate guessing.
3. **Make surgical, casual edits at ANY LOD — finer details & linked objects follow along (`lod op=edit`):**
   - **One-shot inline scoping:** call `lod op=edit` directly with `target`, `level` (`0..max` or `"display"`/`-1`), and `around="pin:..."`, `region`, `seam`, `z_range_mm`, or `plane_range` (defaults to object axes with centroid pivot for `scale`/`rotate_deg`).
   - **Sculpting & sharpening primitives:** geodesic `grab` (`anchor="pin:..."` or `[x,y,z]`), `crease_line` (supports `edge_path`, `pin:` waypoints, and `project_to_surface=True`), `creases_path` (semi-sharp Catmull-Clark creases along geodesic vertex path), `relax_iters` (volume-preserving tangential smooth), `flatten`, `pivot` + `blend_radius_mm` joint rotation, `conform` (`"outside"|"shrinkwrap"|"band"` BVH clearance), `clear_deltas`/`damp_deltas`.
   - **Universal `mirror_x=True`:** works identically on single symmetric meshes (fast sparse KDTree at L1..L3, topological BFS at L0) AND automatically mirrors sibling `_L`/`_R` twin objects (`Eyelash_L` → `Eyelash_R`, `Hair_Side1_L` → `Hair_Side1_R`, `Outfit_Boot_L` → `Outfit_Boot_R`)!
   - **Multi-object delta-field propagation:** pass `propagate_to="Outfit_*,Hair_*"` (soft IDW follow) and `rigid_follow="Eyeball_*,Hair_Clip_*"` (rigid socket follow) so clothes, hair, lashes, and eyeballs move seamlessly with macro `Body` edits!
   - **Symmetry recovery & multi-part diagnostics:** `lod op=symmetrize` (with `rebuild_half=True` to mirror clean `+X` half while preserving all L1..Lmax fine deltas, creases, and pins) and batch wildcard `lod op=diagnose target="Outfit_*" against="Body"` for sub-second self-intersection & clearance audits.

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
