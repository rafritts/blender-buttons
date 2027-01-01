# Project Vision — Blender Buttons

Frontier models handle multi-part hard-surface assemblies and procedural scripts well, yet still break down on **continuous, branching organic/stylized meshes** (a hand, a face, a character body) — not because coordinates themselves are unreadable, but because **world-space dead reckoning** and **thousands of coupled vertices** exceed what an LLM can reason over at once.

**Blender Buttons** centers on **multiresolution LOD + derived local-frame authoring (`lod`)** backed by phased `bpy`/`bmesh` execution (`exec`), structural + topology quality gates (`validate`), tactile calipers (`feel`), and visual patch/turnaround inspection (`inspect`).

## Core Pillars

1. **Multiresolution LOD + Local-Frame Authoring (`lod` & `bb.lod.*`):**
   - Continuous meshes are stored as exact **Catmull-Clark multiresolution pyramids** (`L0 → L1 → … → Lmax`) persisted on the `.blend` mesh datablock.
   - Every finer level stores sparse offsets in the **local tangent frame** of its smooth subdivided parent, so editing at **any** LOD level propagates ("follows along") cleanly through all finer levels with zero T-junctions and zero discarded detail.
   - Zooming into any region, seam (`seam="thumb,palm"`), or face patch opens a **~15–60 vertex window** in a deterministic, metric-unit (**mm**) local coordinate frame `(origin, +X, +Y, +Z)`, paired with `lod op=view` (patch highlighted over neutral clay + true quad wireframe + RGB local axis bars).
   - LOD-0 branching topology can be bootstrapped cleanly via `lod op=create_box` + `lod op=branch`, `lod op=from_skeleton`, or `lod op=init` on any `bmesh` cage.

2. **Phased, transactional authoring (`exec`):**
   Runs Python/`bpy`/`bmesh` with `bb.*` (including `bb.lod.*`), real pre/post scene diffing, single-step undo, and automatic rollback on exceptions, `dry_run=True`, or `strict=True`.

3. **Forced correctness & anti-triangle-soup quality (`validate` + `feel`):**
   Structural checks (z-fighting, below-floor, signed-volume inverted normals, degenerate faces, non-manifold edges, self-intersections, Euler consistency, clipping) + quad/pole/UV/GN/shader quality gates + exact BVH calipers (`resting`, `contacts`, `clearance`, `profile`, `section`, `silhouette`).

4. **Visual checkpointing & shared-canvas safety (`inspect`, `history`, `connect`):**
   2×2 contact sheets (`lod op=view` patch focus + RGB axes, and `inspect op=turnaround` clay / true-quad wireframe / shaded) returned inline as MCP images, with external-mutation interlock safety over a live Blender window.
