---
description: Curate and save the current session into cortex memory (working memory + a session log).
allowed-tools: Bash(python3:*), Read, Edit, Write
---

Save the current state of this conversation into cortex memory. This is a
**curated** save — distil, don't transcribe.

1. **Update working memory.** Edit the `NOW` section of `.cortex/state.md`:
   current priorities, active threads, and where to pick up next. Replace stale
   items; keep it tight. (Create `.cortex/state.md` if it doesn't exist, or run
   `cortex init` first.)
2. **Write the session log + reindex** by running:

   ```
   python3 "${CLAUDE_PLUGIN_ROOT}/bin/cortex.py" save --title "<short title>" --summary "<2-5 sentence distilled summary>"
   ```

   In vault mode this writes an Obsidian-native `[[wikilinked]]` note automatically.
3. Confirm to the user in one line what was saved.

Keep the whole thing lean — durable working memory, not a full transcript. For a
deeper cleanup of the long-term `memory/` files, suggest the **memory-curator** agent.
