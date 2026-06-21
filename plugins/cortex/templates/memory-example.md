---
name: example-memory
description: A one-line summary used to decide relevance during recall.
type: reference
---

This is what a long-term memory file looks like. One atomic idea per file.

- Frontmatter carries `name`, `description`, and `type`
  (`reference` / `project` / `user` / `feedback` / `note`).
- Link related notes with `[[name]]` — cortex builds a graph from these, and the
  cosmos GUI draws them as constellations. Graph-aware recall (`--hop`) follows
  them one step.
- Keep it tight. Recall stays high-signal and cheap to load when each note says
  one clear thing. See [[example-memory]] (a self-link, just to show the syntax).

Add a one-line pointer to this file in `MEMORY.md` so the index stays honest.
