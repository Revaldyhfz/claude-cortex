---
description: Launch the cortex "cosmos" GUI — inspect your memory in the browser (zero tokens).
allowed-tools: Bash(python3:*), Bash(nohup:*)
---

Launch the cortex cosmos GUI in the background and give the user the URL.

Run (background, so it doesn't block):

```
nohup python3 "${CLAUDE_PLUGIN_ROOT}/bin/cortex.py" serve --port 7878 >/tmp/cortex-ui.log 2>&1 &
```

Then tell the user it's running at **http://127.0.0.1:7878/** — a constellation of
their memory they can browse, search, and click through. Remind them that browsing
here costs **zero tokens** (it reads the local store directly), unlike asking you to
recall things. If port 7878 is busy, retry with `--port 7879`.
