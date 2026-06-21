---
description: Rebuild the cortex search index from the memory store.
allowed-tools: Bash(python3:*)
---

Rebuild the cortex FTS5 index:

```
python3 "${CLAUDE_PLUGIN_ROOT}/bin/cortex.py" index --rebuild
```

Then report the counts (added / changed / removed) to the user in one line.
