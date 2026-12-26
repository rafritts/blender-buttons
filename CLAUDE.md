# blender-buttons

An MCP server and Blender 5.x extension built around **phased Python/`bpy` authoring (`exec`)** backed by real pre/post scene diffing, transactional undo/rollback, structural + anti-triangle-soup quality gates (`validate`), tactile calipers (`feel`), salience landmark windows (`look`), deep object/shader inspection (`scene op=inspect`), and clay / true-quad-wireframe / shaded turnaround contact sheets (`inspect`).

Start with `README.md`; read `GUIDANCE_FOR_LLMS.md` before modeling. Design philosophy lives in `project-vision.md`; issue tracking lives in `bugs.md` and `gaps.md`.

## Sister project: ue-buttons

`~/workspace/ue-buttons` (github.com/rafritts/ue-buttons) is the same philosophy
projected onto Unreal Engine 5 — same author, same partnership model (human owns
taste/playtesting, agent owns precision/mechanical verification), same core concepts
(auto-status, perception, quality gates, gaps discipline).

- Concepts proven here get ported there; friction found there sometimes reveals design
  debt here. When changing a core concept in either repo, consider whether the sister
  should follow.
- Conventions deliberately differ where the engines do: Blender is meters, front = −Y;
  UE is centimeters, front = +X. Don't "fix" one to match the other.
