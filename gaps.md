# MCP gaps

> **This file is a live worklist of CURRENT, OPEN gaps only.** No history lives here.
> Shipped, fixed, or retired gaps are **deleted, not archived** — use `git log -- gaps.md`
> / `git blame` to see anything past. No changelogs, no "what we shipped," no "considered
> and declined." When a gap is closed, **delete its entry**. G-numbers are **stable and
> never reused** — a missing number just means that gap was retired.

## North star

The agent's vision can **judge** but cannot **measure**; it reasons over outlines,
profiles, scalars, and named regions — never coordinate dumps. The server's job is to let
it stay in **intent-space** ("wrap the grip", "seat the bulb", "rest it on the desk") and
hand back **legible ground truth** instead of making it dead-reckon coordinates. Every gap
below is a place the agent was forced out of intent-space — into hand-trig, a self-managed
mode, or a number it couldn't trust. A gap is a general Blender primitive, never a
task-specific shortcut.


## Open gaps

_Logged 2026-11-26 from the donut v6 session (Blender 5.3.0, server verified against 5.2)._

### G240 — no read for what a live Geometry-Nodes modifier emits
`modifier op=add_asset` reports `emits: N instance(s)`. After `modifier op=modify
inputs={…}` nothing does: the modify receipt echoes the dials, `modifier op=list` shows the
stack, `object op=describe` shows the host's size. The scatter went from "emits 0" to an
unknown count and the agent had no way to confirm it landed. General primitive: every
receipt and read that touches a NODES modifier reports its evaluated instance count
(and realized vert count), the same line `add_asset` already prints.

### G241 — a scatter cannot be scoped to a region of its host
`Scatter on Surface` exposes `Selection` and `Distribution Mask`, both fields, and the
verb only passes scalars. A handle or vertex group cannot be bound to them. On a
solidified shell the points therefore spread over the hidden inner wall and the underside
as well as the visible face, so the visible density is a guess (asked for 500 to get
roughly half). General primitive: field-typed modifier inputs accept a named
handle / vertex group / attribute.

### G242 — two verbs name a selection, and the obvious one refuses hand-built ones
`select op=claim name=outer_rim` on a selection composed with `by_radius` + `between
action=INTERSECT` fails with "a bare claim has nothing to work from". The working call
is `feel op=handle name=outer_rim`. The `claim` schema says "omit candidate= to run
algebra on the current selection", which reads as if christening the current selection
is supported. General primitive: one way to name the live selection, reachable from
`select`.

### G243 — `script op=batch` covers a fraction of the verb surface
`select` is not in the v0 map at all, and `object` maps only delete/duplicate/join/rename
(no `group`, no `visibility`). The pick-then-grab drip loop and the hide-N-prototypes loop
are exactly the countable repetition `script` exists for, and both needed extension tool
names (`pick_element`, `set_object_visibility`) that no schema enumerates; they were
guessed from `last_action` labels. General primitive: the batch map is the verb surface,
or the error lists the tool name for the op it refused.

### G244 — visibility has no read, and a batch journal hides which object a step touched
After hiding four prototypes by name, `scene op=tree` shows no hidden/render state, and
the script journal reported `focus=Sprinkle_green` and `touched: Sprinkle_green` for all
four steps (the viewport-active object, not the named one). Whether four objects or one
were hidden is not readable. General primitive: the tree marks viewport/render-hidden
objects, and a journal row names the object the step acted on.
