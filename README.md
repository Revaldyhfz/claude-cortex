<div align="center">

# 🌌 cortex

**Persistent memory for Claude Code — that remembers so you don't have to.**

cortex auto-loads your working memory when a session starts, auto-saves state when
it ends, gives you fast ranked recall, plugs into your **Obsidian vault**, and ships
a token-free "cosmos" GUI to browse it all.

*Zero dependencies. One plugin. Your second brain, on autopilot.*

</div>

---

## Why

Claude Code forgets everything between conversations. Note tools (and their MCPs)
are **passive** — they only help *if you remember to use them*. cortex is different:
it's wired into the session lifecycle, so memory builds itself.

- 🧠 **Auto-load on start** — every new session boots with your working memory already
  in context. Claude knows where you left off.
- 💾 **Auto-save on end** — when a conversation wraps, it distils itself into durable
  memory. You never have to remember to "save state."
- ⚡ **Fast recall** — SQLite **FTS5 / BM25** over your notes, sessions, and memory.
  Local, ranked, incremental. No network, no app to keep open.
- 🪐 **Cosmos GUI** — a constellation of your memory you can browse and search in the
  browser. Reading it here costs **zero tokens**.
- 🔮 **Obsidian vault mode** — point cortex at your vault and your Claude Code sessions
  become native `[[wikilinked]]` notes in **your own graph, backlinks, and Dataview**.
  *Your second brain finally updates itself from your AI work.*

## Install

```
/plugin marketplace add Revaldyhfz/claude-cortex
/plugin install cortex
```

Then, in any project you want memory for:

```
/cortex:index      # scaffolds .cortex/ and builds the index
```

That's it. Work normally — cortex loads context on start and captures it on end.
Requires **Python 3.9+** (which you already have). No pip install, ever.

## How it works

```
   session starts ───▶ SessionStart hook ──▶ injects your working memory (capped, cached)
        │
   you work normally
        │
   session ends ─────▶ Stop hook ──▶ Claude distils + writes a session log + reindexes
                       SessionEnd hook ──▶ archives the transcript (safety net)
        │
   next session ─────▶ loads where you left off ◀── the loop closes itself
```

Everything is precomputed at write-time, so the hot paths (load on start, recall,
the graph) are effectively instant. The engine, search, and GUI are **pure local
Python + SQLite** — they spend **zero LLM tokens**.

## Commands

| Command | What it does |
|---|---|
| `/cortex:recall <query>` | Ranked, graph-aware search across your memory |
| `/cortex:save-state` | Curate + save the current session now |
| `/cortex:index` | (Re)build the search index |
| `/cortex:ui` | Launch the cosmos GUI at `http://127.0.0.1:7878` |

Plus two maintenance agents: **`session-archivist`** (writes clean session logs) and
**`memory-curator`** (dedups, prunes, fixes `[[links]]`).

## The store

```
.cortex/
  state.md        working memory — the "now" snapshot (auto-loaded on start)
  sessions/       dated session logs (+ _transcripts/ safety archive)
  memory/         long-term notes + MEMORY.md index
  index.db        SQLite FTS5 index (gitignored)
  cortex.toml     config
```

Memory files use light frontmatter (`name`, `description`, `type`) and link with
`[[name]]`. The CLI is yours too: `cortex recall <q> --hop`, `cortex context`,
`cortex stats`, `cortex ui`.

## Obsidian vault mode

Edit `.cortex/cortex.toml`:

```toml
mode            = "vault"
vault_root      = "~/MyVault"
notes_dir       = "AI"            # where session notes are written
daily_notes_dir = "Daily"        # optional: append a session bullet here
index_globs     = ["AI/**", "Projects/**"]   # what cortex indexes for recall (scoped)
```

Now every session auto-distils into an Obsidian-native note in your vault — with
Dataview-friendly frontmatter and `[[wikilinks]]` — that shows up in **your graph,
backlinks, and daily note**. cortex also indexes your existing notes (`index_globs`)
so they become Claude Code's recall corpus. Two-way, hands-free, no Obsidian plugin
required.

## vs Obsidian MCP

|  | Obsidian MCP | **cortex** |
|---|---|---|
| Pieces to run | app + REST plugin + MCP server | self-contained, 0 deps |
| App must be open? | yes | no |
| Per-query path | HTTPS hop into the app | local SQLite read |
| Auto-load / auto-save | ✗ (passive tools) | ✓ (lifecycle hooks) |
| Inspect | Obsidian graph (in app) | cosmos GUI (token-free) |

cortex's edge isn't the store — it's the **automation**. And in vault mode, it
*feeds* your Obsidian instead of competing with it.

## Token cost

By design, cortex is **net token-negative**: a small curated load on start replaces
re-explaining context, and the GUI lets you inspect memory for free. The hot paths
are capped (~1.5K tokens) and cache-friendly; the engine and GUI cost nothing.

## Contributing

PRs welcome. Run the test suite (stdlib only):

```
python3 -m unittest discover -s tests
```

## License

MIT © 2026 Cro. Built with ❤️ for the Claude Code community.
