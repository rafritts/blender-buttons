# blender-buttons

A focused **9-tool** MCP server and Blender 5.x extension built around **phased Python/`bpy` authoring**, backed by real pre/post scene diffing, transactional undo/rollback, anti-triangle-soup topology/UV/shader/GN quality gates, tactile calipers, and 2×2 clay / true-quad-wireframe / shaded turnaround contact sheets.

## 9 MCP Tools

| Tool | Purpose |
|---|---|
| `exec` | Phased Python/`bpy` runner (`__name__ == "__main__"`, `bb` helpers, stdout capture, exact pre/post diffing on raw `bpy`/`bmesh`/`runpy`, single undo step, rollback on error / `dry_run` / `strict`, auto baseline sync, scoped `validate` + `quality`). |
| `validate` | Structural floor (`z_fight`, `below_floor`, closed-mesh signed-volume `inverted_normals`, `degenerate`, `non_manifold`, `self_intersection`, Euler consistency, `clipping` with region hints + persistent `expect` tripwires) + quality gate (quad/tri/ngon %, tuned high-valence poles, loose geo, unapplied/non-uniform/negative scale, UV presence/OOB/stretch p95, GN zero-output check, unlinked Material Output check, evaluated GN instance counts). |
| `feel` | Exact spatial calipers (`describe`, `contacts`, tilted- and concave-aware BVH `resting`, `clearance`, `distance`, `gap`, `aligned`, `symmetry`, `profile`, `section`, `silhouette`, `aim`, `radial`) + named vertex-group handles (`handle`, `handles`, `accept`, `forget`). Collection-Instance aware. |
| `lod` | Multiresolution Catmull-Clark LOD + local-frame authoring (`init`, `create_box`, `branch`, `from_skeleton`, `tag`, `set_level`, `open`, `zoom`, `up`, `read`, `edit`, `view`, `status`, `reset`). Edits at any LOD store tangent-space deltas and propagate ("follow along") across all finer levels; `view` renders a 2×2 patch focus sheet with coral highlight, quad wireframe, and RGB `+X/+Y/+Z` local axis bars. |
| `inspect` | Visual checkpointing: 2×2 `turnaround` contact sheets (`clay`, **true quad `wireframe`** with `wireframe_basis="cage"|"evaluated"`, `shaded`) returned with inline MCP `Image` content, isolated asset orientation `calibrate` sheets (`+X` red / `+Y` green axis bars), single `render`, exact FOV-based `rig` (`fit=True`), optional `texture_limit`, `check_framing`, `check_focus`, `check_exposure`, `check_visible`, `render_settings`, viewport/camera controls. |
| `scene` | Outliner `tree` (with `[V-off]`/`[R-off]`/`[EXCL]`/`[INST→...]` flags & evaluated GN instance counts), `status`, lock-exempt live `selection` (6-way cardinal surface gaps), 9-point raycast `snap`, `vram` audit, `dedup_images`, deep `inspect`, `new`, `delete`, GN-safe `visibility`. |
| `history` | `list`, `undo`, `redo`, `undo_to`, `mark`, `restore`, `diff`, `changes`, `acknowledge` (human-UI external-mutation interlock). |
| `file` | `.blend` `save` (with `pack=False` option)/`open`/`list` + `import`/`export` (`.usd`, `.usda`, `.usdc`, `.glb`, `.gltf`, `.obj`, `.fbx`, `.stl`, `.blend`) + prototype-isolated `import_asset` and `place_instance`. |
| `connect` | Multi-instance discovery/attach/detach/launch (auto-detects Flatpak `org.blender.Blender` on Linux; non-blocking busy-job heartbeat on `ping`). |

## Quick Start

1. **Build & install the Blender 5.x extension:**
   ```bash
   ./build_extension.sh
   # In Blender: Edit → Preferences → Extensions → Install from Disk → blender_buttons.zip
   ```
2. **Connect your MCP client** (configured in `.mcp.json`):
   ```json
   {
     "mcpServers": {
       "blender-buttons": {
         "command": ".venv/bin/python",
         "args": ["server/main.py"]
       }
     }
   }
   ```
3. **Run checks & tests:**
   ```bash
   .venv/bin/python -m compileall -q server extension
   .venv/bin/python -c "import server.main"
   ./build_extension.sh
   flatpak run org.blender.Blender --background --python "$PWD/tests/test_e2e.py"
   .venv/bin/python tests/test_mcp_wire.py
   ```

See [GUIDANCE_FOR_LLMS.md](GUIDANCE_FOR_LLMS.md) for the phased authoring loop and Blender 5.x API notes, and [project-vision.md](project-vision.md) for the design philosophy.
