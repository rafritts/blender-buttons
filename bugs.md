# bugs.md — repo defects & open-source readiness

Unlike `gaps.md` (tool-surface friction found while modeling), this file tracks defects
in the repo itself — docs, packaging, tests, hygiene, and implementation that violates
an existing contract. Numbered **B#**, stable, delete when fixed.

_Seeded 2026-07-09 by an open-source-readiness audit. Shipped, fixed, or retired bugs
are deleted, not archived — use `git log -- bugs.md` / `git blame` to see anything
past. B-numbers are stable and never reused._

---


## B18 — the techniques shelf is still advertised after its files were dropped

`cd3aed3` deleted `techniques/` and `recipes/`, but the teaching channel still points at
them, so a blind agent is sent to a dead end on its first move.

- `server/guidance.py` keeps the hard-coded `TECHNIQUES` index. `look op=guide
  topic=techniques` lists five slugs; `topic=form-blockout` (and every other slug) raises
  a raw `[Errno 2] No such file or directory: …/techniques/form-blockout.md`.
- `GUIDANCE_FOR_LLMS.md` ("Before any tool: classify the form") tells the agent to start
  every asset with `guidance://techniques/form-blockout` and mentions `recipes/`.
- `README.md` links `recipes/donut/donut.md`, `recipes/donut/donut_hero.png` (the hero
  image), `techniques/`, and lists both directories in the repo layout.
- `CLAUDE.md` cites `experiments/ue5-buttons-handoff.md`, also removed.

Fix is one of: restore the technique files, or retire the index, the
`guidance://techniques/*` resources, the `look op=guide topic=` slugs, and the doc
references together. Found 2026-11-26 at the start of a donut session.
