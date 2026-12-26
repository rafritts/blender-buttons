# Blender Buttons — Guidance for LLMs

## Core Loop

1. **Block out clean quads (`exec`):** Author primary silhouettes with `bmesh`, Subdivision Surface, Mirror, and Solidify. Keep base cages low-poly and quad-dominant.
2. **Read the receipt (`validate` + `feel`):** Every `exec` reports exact `created`/`touched`/`deleted`, scoped structural validation (with region hints on clips), and topology/UV/GN/shader quality warnings. Use `feel op=resting` and `feel op=contacts` for exact grounding and clearance.
3. **Inspect visually (`inspect op=turnaround`):**
   - `style="clay"` — proportions, silhouette, grounding under neutral 3-point light.
   - `style="wireframe" wireframe_basis="cage"` — **control-cage quad loops** (default, disables Subsurf/Multires temporarily). Pass `wireframe_basis="evaluated"` to inspect post-Subsurf density.
   - `style="shaded"` — materials, roughness breakup, lighting.
   - Returns both a compact text summary and an inline MCP `Image` by default (`return_image=True`).
4. **Iterate with safety:** Use `dry_run=True` to preview diffs/validation without mutating, `strict=True` to auto-rollback on structural failures, and `history op=undo` to revert an entire `exec` phase in one step.

## `bb` Helpers Inside `exec`

- `bb.bbox(obj)`, `bb.eval_bbox(obj)`, `bb.center(obj)`
- `bb.inspect_object(obj=None)`, `bb.inspect_material(mat)` — deep modifier, shader graph trace, vertex group, UV, and shape-key inspection for existing scenes.
- `bb.rest_on(obj, target=None, z=0.0, offset=0.0)` — BVH downward-raycast grounding across all evaluated vertices (handles both concave supports and tilted resting objects like a spoon on a saucer rim).
- `bb.snap_to_surface(obj, target, direction=(0, 0, -1), offset=0.0)`
- `bb.hide_collection(name, hide=True)` — hides prototype collections via `layer_collection.exclude` so GN `Collection Info` stays populated in the viewport.
- `bb.ensure_material(name, base_color=None, roughness=None, metallic=None)` — returns `(mat, bsdf, nodes, links)` with no Blender 5.3 deprecation warnings.
- `bb.socket(node, name, sock_type=None, is_output=False)` — resolves duplicate socket names on `ShaderNodeMix` / `FunctionNodeCompare`.
- `bb.set_cycles_gpu(samples=64, denoise=True, view_transform='AgX', look='AgX - Medium High Contrast')`
- `bb.feel(op, **kwargs)`, `bb.validate(targets=None)`, `bb.quality(targets=None)`, `bb.handle(name)`, `bb.handles()`, `bb.expect(a, b="", reason="", check="clipping")`

## Blender 5.x API Notes

- Render engines: `CYCLES` (prefer `bb.set_cycles_gpu()`) or `BLENDER_EEVEE` (never `BLENDER_EEVEE_NEXT`).
- Geometry Nodes: group input/output nodes are `NodeGroupInput` and `NodeGroupOutput`.
- Never set `hide_viewport=True` on Geometry Nodes prototype collections — use `bb.hide_collection()` or `scene op=visibility`.
- Avoid unconditional `mat.use_nodes = True` — use `bb.ensure_material()`.
