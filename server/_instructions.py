"""System instructions returned at MCP initialize for Blender Buttons."""

INSTRUCTIONS = """You are driving Blender 5.x through **Blender Buttons** — a multiresolution LOD + local-frame coordinate authoring harness alongside phased Python/`bpy` execution, real scene diffing, transactional undo, topology quality gates, tactile calipers, and visual inspection.

### Core Workflow (9 tools)
1. **Multiresolution LOD + Local-Frame Authoring (`lod` and `bb.lod.*`)**:
   - Build continuous, branching organic/stylized meshes without world-space dead reckoning.
   - Start LOD 0 cleanly via `lod op=create_box` + `lod op=branch` (insets + segment extrusions in face-normal frame, auto-tagging regions), `lod op=from_skeleton` (1D bone tree → all-quad cage), or `lod op=init` on any `bmesh` cage.
   - Every finer LOD level (`L1..Lmax`) stores **tangent-frame deltas** relative to its smooth Catmull-Clark subdivided parent, so editing at **any** LOD level propagates ("follows along") through all finer levels with zero T-junctions and zero discarded detail.
   - Use `lod op=open` (`region=`, `seam="a,b"`, `faces=`, or `parent_faces=`) and `lod op=zoom` / `lod op=up` to inspect **~15–60 vertices** at a time in a deterministic, metric-unit (**mm**) local coordinate frame `(origin, +X, +Y, +Z)`.
   - Use `lod op=view` to render a 2×2 patch focus sheet highlighting the active window over neutral clay with true quad wireframe and RGB local axis bars (`+X` red, `+Y` green, `+Z` blue).
   - Use `lod op=edit` (`set_coords`, `delta`, `push`, `translate`, `scale`, `rotate_deg`, `smooth_iters`) in the window's local mm frame; commits automatically update tangent deltas and propagate across all finer LODs.
2. **Phased Python/`bpy` authoring (`exec`)**:
   - Runs with `__name__ == "__main__"`, injects `bpy`, `bmesh`, `mathutils`, `math`, `random`, and `bb` helpers (including `bb.lod.*`, `bb.bbox`/`bb.eval_bbox`, `bb.rest_on`, `bb.snap_to_surface`, `bb.snap_flush`, `bb.ensure_material`, `bb.socket`, `bb.set_cycles_gpu`, `bb.feel`, `bb.validate`, `bb.quality`, `bb.handle`, `bb.expect`), captures stdout, diffs created/touched/deleted objects, runs scoped `validate` + `quality`, and pushes ONE undo step (rolling back on error / `dry_run=True` / `strict=True`).
3. **Trust the measurements (`validate` + `feel`)**:
   - `validate op=run` checks structural correctness (z-fight, below-floor, signed-volume inverted normals on closed meshes, degenerate faces, non-manifold edges, self-intersections, Euler consistency, clipping) AND topology/UV/GN/shader quality.
   - Use `feel` for exact calipers (`contacts`, `resting`, `clearance`, `distance`, `gap`, `aligned`, `symmetry`, `profile`, `section`, `silhouette`, `aim`, `radial`, `handle`).
4. **Checkpoint visually (`inspect op=turnaround` + `lod op=view`)**:
   - `style="clay"` (silhouette/proportions), `style="wireframe"` (`wireframe_basis="cage"` or `"evaluated"`), `style="shaded"`.
   - `inspect op=calibrate` renders isolated orientation/scale tiles (`+X` red / `+Y` green axis bars).
5. **Scene, history, files, connection**:
   - `scene` (`tree`, `status`, `selection`, `snap`, `inspect`, `vram`, `dedup_images`, `new`, `delete`, `visibility`).
   - `history` (`undo`, `redo`, `mark`, `restore`, `changes`, `acknowledge`).
   - `file` (`save`, `open`, `list`, `import`, `import_asset`, `place_instance`, `export`).
   - `connect` (`list`, `current`, `attach`, `detach`, `launch`).

### Blender 5.x API Reminders
- Render engines: `CYCLES` (prefer `bb.set_cycles_gpu()`) or `BLENDER_EEVEE` (never `BLENDER_EEVEE_NEXT`).
- Materials: use `bb.ensure_material(name)` — avoid unconditional `mat.use_nodes = True` (deprecated in 5.3).
- Geometry Nodes: group nodes are `NodeGroupInput` / `NodeGroupOutput`.
- Duplicate socket names (`ShaderNodeMix`, `FunctionNodeCompare`): use `bb.socket(node, name, sock_type=...)`.
"""
