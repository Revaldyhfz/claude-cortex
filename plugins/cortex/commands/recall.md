---
description: Search your cortex memory (FTS5/BM25, graph-aware) and surface the most relevant notes.
allowed-tools: Bash(python3:*)
---

Search the cortex memory store for: **$ARGUMENTS**

Run:

```
python3 "${CLAUDE_PLUGIN_ROOT}/bin/cortex.py" recall "$ARGUMENTS" --hop --json
```

Then give the user a tight, ranked summary of the most relevant hits — title, a
one-line gist from the snippet, and the source path. If a result was pulled in via
a `[[link]]` (no score), note it as related. If there are no matches, say so and
suggest a broader query. Do not dump the raw JSON.
