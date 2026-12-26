# Project Vision — Blender Buttons

Frontier models can author clean `bmesh` geometry, Geometry Nodes, and procedural Principled BSDF shader graphs directly in Python. What breaks in practice is not authoring syntax — it is working **blind**: misplaced parts, hidden interpenetrations, inverted normals, unapplied non-uniform scale, broken node links, empty scatters, and triangle soup.

**Blender Buttons** is a small MCP server and Blender 5.x extension built around giving an LLM ground-truth perception, quality gates, visual checkpointing, and transactional safety over a live Blender instance.

## The Four Pillars

1. **Phased, transactional authoring (`exec`):**
   Models build in clean phases (`bmesh` silhouette → modifiers & Geometry Nodes → UVs & shaders → lighting & camera). Every `exec` runs with `__name__ == "__main__"`, exposes ergonomic `bb.*` helpers, captures stdout, diffs real pre/post scene state (`created`, `touched`, `deleted`, materials, collections), commits as one undoable unit with snapshot-verified undo/redo convergence, and rolls back automatically on exceptions, `dry_run=True`, or `strict=True`.

2. **Forced correctness & anti-triangle-soup quality (`validate`):**
   Structural defects (z-fighting, below-floor dips, closed-mesh signed-volume inverted normals, degenerate faces, non-manifold edges, self-intersections, Euler inconsistencies) are checked automatically on every phase. Intentional relationships (clipping, open boundaries, self-intersections, below-floor bodies) use positive, bidirectional `expect` tripwires instead of blind ignores. Quality gates track quad/tri/ngon ratios, high-valence poles, loose geometry, unapplied/non-uniform/negative scale, UV presence/OOB/stretch, Geometry Nodes zero-output modifiers, unlinked Material Outputs, and evaluated GN instance counts.

3. **Tactile perception & deep introspection (`feel`, `look`, `scene op=inspect`):**
   Exact BVH calipers replace coordinate guessing: `resting` (handles concave dishes and tilted objects across rims), `contacts`, `clearance`, `distance`, `gap`, `aligned`, `symmetry`, `profile`, `section`, `silhouette`, `aim`, `radial`, and named vertex-group handles. `look` opens recursive salience landmark windows on imported or unfamiliar meshes. `scene op=inspect` returns a concise dossier of transforms, modifiers and RNA/GN params, traced shader node chains, vertex groups, shape keys, and UV layers.

4. **Visual checkpointing & shared-canvas safety (`inspect`, `history`, `connect`):**
   `inspect op=turnaround` renders labeled 2×2 contact sheets in `clay` (silhouette and lighting), `wireframe` (true control-cage quad edge flow via Geometry Nodes, or evaluated density), and `shaded` modes — returning inline MCP images directly alongside compact receipts. An external-mutation interlock detects human UI edits between calls and pauses mutations until the agent re-grounds and acknowledges, keeping a live Blender desktop window a safe shared canvas.

## Partnership Model

- **Human** owns taste, artistic direction, and live viewport review.
- **Agent** owns precision, clean topology, mechanical verification, and fast iteration.
- **Server** owns ground truth, guardrails, transactional safety, and honest reporting.
