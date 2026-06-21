#!/usr/bin/env python3
"""cortex — a portable, zero-dependency memory engine for Claude Code.

One self-contained module (Python 3.9+, stdlib only). It maintains a small
file-based memory store and a fast SQLite FTS5 (BM25) index over it, and powers:

  - auto-load on session start   (`cortex context`)
  - auto-save on session end      (`cortex save`)
  - fast ranked recall            (`cortex recall <q> [--hop]`)
  - a token-free "cosmos" GUI      (`cortex ui` / `cortex serve`)
  - Obsidian vault mode            (writes native [[wikilinked]] notes)

Design notes:
  * Everything is precomputed at write-time; reads are trivial (the SessionStart
    hook just emits a cached blob).
  * No external dependencies — sqlite3 + FTS5 ship with CPython.
See the design spec for the full rationale.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

# ───────────────────────────── constants ──────────────────────────────────────

CONTEXT_TOKEN_BUDGET = 1500           # ~ chars*4; we cap by chars below
CHARS_PER_TOKEN = 4
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


# ───────────────────────────── config ─────────────────────────────────────────


class Config:
    """Resolved store configuration. Loaded from cortex.toml if present."""

    def __init__(self, home: Path, data: Dict[str, object]):
        self.home = home
        self.mode = str(data.get("mode", "standalone"))
        self.vault_root = _expand(data.get("vault_root")) if data.get("vault_root") else None
        self.notes_dir = str(data.get("notes_dir", "AI"))
        self.daily_notes_dir = data.get("daily_notes_dir")
        globs = data.get("index_globs")
        self.index_globs: List[str] = list(globs) if isinstance(globs, list) else []
        self.autosave_interval = int(data.get("autosave_interval", 600))

    @property
    def is_vault(self) -> bool:
        return self.mode == "vault" and self.vault_root is not None


def _expand(p) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(str(p)))).resolve()


def _mini_toml(text: str) -> Dict[str, object]:
    """Tiny tolerant TOML reader for our flat config (zero-dep, 3.9-safe).

    Supports: `key = "string"`, `key = 123`, `key = true/false`,
    `key = ["a", "b"]`, and `[section]` headers (flattened — we only use one).
    """
    out: Dict[str, object] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("["):
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if val.startswith("[") and val.endswith("]"):
            items = [v.strip().strip('"').strip("'") for v in val[1:-1].split(",")]
            out[key] = [v for v in items if v]
        elif val.lower() in ("true", "false"):
            out[key] = val.lower() == "true"
        elif val and val[0] in "\"'":
            out[key] = val.strip("\"'")
        else:
            try:
                out[key] = int(val)
            except ValueError:
                out[key] = val.strip("\"'")
    return out


def load_config(home: Optional[Path] = None) -> Config:
    home = home or Path(os.environ.get("CORTEX_HOME", ".cortex")).resolve()
    cfg_file = home / "cortex.toml"
    data: Dict[str, object] = {}
    if cfg_file.exists():
        data = _mini_toml(cfg_file.read_text(encoding="utf-8"))
    return Config(home, data)


# ───────────────────────────── store paths ────────────────────────────────────


class Store:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.home = cfg.home
        self.db_path = self.home / "index.db"
        self.state = self.home / "state.md"
        self.sessions = self.home / "sessions"
        self.memory = self.home / "memory"
        self.memory_index = self.memory / "MEMORY.md"
        self.context_cache = self.home / "context.cache"
        self.graph_cache = self.home / "graph.json"
        self.last_autosave = self.home / ".last_autosave"

    def ensure(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.sessions.mkdir(exist_ok=True)
        (self.sessions / "_transcripts").mkdir(exist_ok=True)
        self.memory.mkdir(exist_ok=True)

    def source_files(self) -> List[Path]:
        """Files that get indexed, depending on mode."""
        files: List[Path] = []
        if self.state.exists():
            files.append(self.state)
        files += sorted(self.sessions.glob("*.md"))
        files += sorted(self.memory.glob("*.md"))
        if self.cfg.is_vault and self.cfg.vault_root:
            for pattern in self.cfg.index_globs:
                files += sorted(self.cfg.vault_root.glob(pattern))
        # dedupe, keep only real files
        seen, out = set(), []
        for f in files:
            rf = f.resolve()
            if rf not in seen and rf.is_file() and rf.suffix == ".md":
                seen.add(rf)
                out.append(rf)
        return out


# ───────────────────────────── database ───────────────────────────────────────

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(
  path UNINDEXED, type, title, body,
  tokenize = 'unicode61', prefix = '2 3'
);
CREATE TABLE IF NOT EXISTS files (
  path TEXT PRIMARY KEY, mtime REAL, size INTEGER, sha TEXT
);
CREATE TABLE IF NOT EXISTS links (
  src TEXT, dst TEXT
);
CREATE INDEX IF NOT EXISTS idx_links_src ON links(src);
CREATE INDEX IF NOT EXISTS idx_links_dst ON links(dst);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA mmap_size=134217728")  # 128 MiB
    con.executescript(SCHEMA)
    return con


# ───────────────────────────── parsing ────────────────────────────────────────


def parse_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    fm: Dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip()
    return fm, text[m.end():]


def doc_title(path: Path, fm: Dict[str, str], body: str) -> str:
    if fm.get("name"):
        return fm["name"]
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem


def doc_type(path: Path, fm: Dict[str, str], store: Store) -> str:
    if fm.get("type"):
        return fm["type"]
    try:
        if path.resolve() == store.state.resolve():
            return "working"
    except OSError:
        pass
    if store.sessions in path.parents:
        return "session"
    if store.memory in path.parents:
        return "memory"
    return "note"


def extract_links(text: str) -> List[str]:
    return [m.strip() for m in WIKILINK_RE.findall(text)]


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


# ───────────────────────────── indexing ───────────────────────────────────────


def index(store: Store, rebuild: bool = False) -> Dict[str, int]:
    store.ensure()
    con = connect(store.db_path)
    if rebuild:
        con.executescript("DELETE FROM docs; DELETE FROM files; DELETE FROM links;")
    known = {row[0]: (row[1], row[2], row[3]) for row in con.execute("SELECT path, mtime, size, sha FROM files")}
    present = set()
    added = changed = 0
    for path in store.source_files():
        key = str(path)
        present.add(key)
        try:
            st = path.stat()
        except OSError:
            continue
        prev = known.get(key)
        if prev and abs(prev[0] - st.st_mtime) < 1e-6 and prev[1] == st.st_size:
            continue  # unchanged — incremental skip
        text = path.read_text(encoding="utf-8", errors="replace")
        sha = _sha(text)
        if prev and prev[2] == sha:
            con.execute("UPDATE files SET mtime=?, size=? WHERE path=?", (st.st_mtime, st.st_size, key))
            continue
        fm, body = parse_frontmatter(text)
        title = doc_title(path, fm, body)
        typ = doc_type(path, fm, store)
        con.execute("DELETE FROM docs WHERE path=?", (key,))
        con.execute("DELETE FROM links WHERE src=?", (key,))
        con.execute(
            "INSERT INTO docs(path, type, title, body) VALUES(?,?,?,?)",
            (key, typ, title, body),
        )
        for dst in extract_links(text):
            con.execute("INSERT INTO links(src, dst) VALUES(?,?)", (key, dst))
        con.execute(
            "INSERT OR REPLACE INTO files(path, mtime, size, sha) VALUES(?,?,?,?)",
            (key, st.st_mtime, st.st_size, sha),
        )
        added += 1 if not prev else 0
        changed += 1 if prev else 0
    # prune deleted files
    removed = 0
    for key in list(known):
        if key not in present:
            con.execute("DELETE FROM docs WHERE path=?", (key,))
            con.execute("DELETE FROM files WHERE path=?", (key,))
            con.execute("DELETE FROM links WHERE src=?", (key,))
            removed += 1
    con.commit()
    # precompute read-time artifacts
    _write_context_cache(store, con)
    _write_graph_cache(store, con)
    con.close()
    return {"added": added, "changed": changed, "removed": removed}


# ───────────────────────────── recall ─────────────────────────────────────────


def _fts_query(q: str) -> str:
    """Make a forgiving FTS5 MATCH query from free text (prefix-OR of terms)."""
    terms = re.findall(r"[\w']+", q)
    if not terms:
        return q
    return " OR ".join(f'"{t}"*' for t in terms)


def recall(store: Store, query: str, k: int = 8, hop: bool = False) -> List[Dict[str, object]]:
    if not store.db_path.exists():
        return []
    con = connect(store.db_path)
    try:
        rows = con.execute(
            """SELECT path, type, title,
                      snippet(docs, 3, '«', '»', ' … ', 12) AS snip,
                      bm25(docs, 5.0, 5.0, 2.0, 1.0) AS score
               FROM docs WHERE docs MATCH ? ORDER BY score LIMIT ?""",
            (_fts_query(query), k),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    results = [
        {"path": r[0], "type": r[1], "title": r[2], "snippet": r[3], "score": round(r[4], 3)}
        for r in rows
    ]
    if hop and results:
        seen = {r["path"] for r in results}
        titles = {r["title"] for r in results}
        for r in list(results):
            for (dst,) in con.execute("SELECT dst FROM links WHERE src=?", (r["path"],)):
                if dst in titles:
                    continue
                row = con.execute(
                    "SELECT path, type, title FROM docs WHERE title=? LIMIT 1", (dst,)
                ).fetchone()
                if row and row[0] not in seen:
                    seen.add(row[0])
                    results.append({"path": row[0], "type": row[1], "title": row[2],
                                    "snippet": "(linked from " + r["title"] + ")", "score": None})
    con.close()
    return results


# ───────────────────────────── context (boot blob) ────────────────────────────


def _now_section(state_text: str) -> str:
    """Extract the '# NOW' section of state.md, or the whole file if absent."""
    lines = state_text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"^#+\s*(📌\s*)?NOW", ln, re.IGNORECASE):
            start = i
            break
    if start is None:
        return state_text.strip()
    out = [lines[start]]
    for ln in lines[start + 1:]:
        if re.match(r"^#\s", ln) or re.match(r"^#+\s*(📌\s*)?(PRIOR|ARCHIVE)", ln, re.IGNORECASE):
            break
        out.append(ln)
    return "\n".join(out).strip()


def build_context(store: Store) -> str:
    parts: List[str] = ["# cortex — working memory"]
    if store.state.exists():
        parts.append(_now_section(store.state.read_text(encoding="utf-8", errors="replace")))
    latest = sorted(store.sessions.glob("*.md"))
    if latest:
        parts.append(f"\n**Most recent session:** `{latest[-1].name}` — run `/cortex:recall` for detail.")
    if store.memory_index.exists():
        idx_lines = [
            ln for ln in store.memory_index.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip().startswith("-")
        ][:12]
        if idx_lines:
            parts.append("\n## Long-term memory index\n" + "\n".join(idx_lines))
    blob = "\n".join(parts).strip()
    cap = CONTEXT_TOKEN_BUDGET * CHARS_PER_TOKEN
    if len(blob) > cap:
        blob = blob[:cap].rsplit("\n", 1)[0] + "\n… (truncated — use /cortex:recall)"
    return blob


def _write_context_cache(store: Store, con: sqlite3.Connection) -> None:
    try:
        store.context_cache.write_text(build_context(store), encoding="utf-8")
    except OSError:
        pass


def emit_context(store: Store) -> str:
    """Hot path: return the precomputed blob; build on miss."""
    if store.context_cache.exists():
        return store.context_cache.read_text(encoding="utf-8", errors="replace")
    return build_context(store)


# ───────────────────────────── graph (for the UI) ─────────────────────────────


def _write_graph_cache(store: Store, con: sqlite3.Connection) -> None:
    nodes, node_ids = [], {}
    for path, typ, title in con.execute("SELECT path, type, title FROM docs"):
        node_ids[title] = path
        nodes.append({"id": path, "title": title, "type": typ})
    edges = []
    for src, dst in con.execute("SELECT src, dst FROM links"):
        if dst in node_ids:
            edges.append({"source": src, "target": node_ids[dst]})
    try:
        store.graph_cache.write_text(json.dumps({"nodes": nodes, "edges": edges}), encoding="utf-8")
    except OSError:
        pass


# ───────────────────────────── save ───────────────────────────────────────────


def _slug(text: str) -> str:
    s = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    return re.sub(r"[\s_-]+", "-", s)[:60] or "session"


def _next_session_name(store: Store, date: str) -> str:
    n = 1
    while (store.sessions / f"{date}_{n:02d}.md").exists():
        n += 1
    return f"{date}_{n:02d}.md"


def save(store: Store, summary: str, title: str = "", tags: Optional[List[str]] = None) -> Path:
    """Write a session note (vault-native in vault mode), update state + index."""
    store.ensure()
    now = _dt.datetime.now()
    date = now.strftime("%Y-%m-%d")
    tags = tags or []
    if store.cfg.is_vault and store.cfg.vault_root:
        notes_dir = store.cfg.vault_root / store.cfg.notes_dir
        notes_dir.mkdir(parents=True, exist_ok=True)
        heading = title or summary.split("\n", 1)[0][:60]
        note = notes_dir / f"{date} {_slug(heading)}.md"
        fm_tags = ", ".join(["session"] + tags)
        body = (
            f"---\n"
            f"date: {date}\n"
            f"type: session\n"
            f"source: claude-code\n"
            f"tags: [{fm_tags}]\n"
            f"---\n\n"
            f"# {heading}\n\n{summary}\n"
        )
        note.write_text(body, encoding="utf-8")
        _append_daily_note(store, now, heading, note)
        target = note
    else:
        name = _next_session_name(store, date)
        target = store.sessions / name
        heading = title or f"Session {name}"
        target.write_text(f"# {heading}\n\n_{now:%Y-%m-%d %H:%M}_\n\n{summary}\n", encoding="utf-8")

    _touch_state(store, now, summary)
    store.last_autosave.write_text(str(now.timestamp()), encoding="utf-8")
    index(store)
    return target


def _append_daily_note(store: Store, now: _dt.datetime, heading: str, note: Path) -> None:
    if not (store.cfg.is_vault and store.cfg.daily_notes_dir and store.cfg.vault_root):
        return
    daily_dir = store.cfg.vault_root / str(store.cfg.daily_notes_dir)
    daily_dir.mkdir(parents=True, exist_ok=True)
    daily = daily_dir / f"{now:%Y-%m-%d}.md"
    line = f"- {now:%H:%M} — [[{note.stem}|{heading}]] _(Claude Code)_\n"
    with daily.open("a", encoding="utf-8") as fh:
        fh.write(line)


def _touch_state(store: Store, now: _dt.datetime, summary: str) -> None:
    stamp = now.strftime("%Y-%m-%d %H:%M")
    first = summary.split("\n", 1)[0][:140]
    if not store.state.exists():
        store.state.write_text(
            f"# Working Memory\n\n## Last updated\n{stamp} — {first}\n\n"
            f"# 📌 NOW\n\n- {first}\n",
            encoding="utf-8",
        )
        return
    text = store.state.read_text(encoding="utf-8", errors="replace")
    text = re.sub(
        r"(##\s*Last updated\s*\n).*?(\n)",
        lambda m: f"{m.group(1)}{stamp} — {first}{m.group(2)}",
        text,
        count=1,
        flags=re.DOTALL,
    )
    store.state.write_text(text, encoding="utf-8")


def should_autosave(store: Store) -> bool:
    """Gate for the Stop hook: only if enough time has passed since last save."""
    if not store.last_autosave.exists():
        return True
    try:
        last = float(store.last_autosave.read_text().strip())
    except (OSError, ValueError):
        return True
    return (_dt.datetime.now().timestamp() - last) > store.cfg.autosave_interval


# ───────────────────────────── init / stats ───────────────────────────────────

TEMPLATES = {
    "state.md": "# Working Memory\n\n> The 'now' snapshot. cortex loads this on session start.\n\n## Last updated\n(none yet)\n\n# 📌 NOW\n\n- Nothing recorded yet. Work normally — cortex captures state when a session ends.\n",
    "MEMORY.md": "# Memory Index\n\n> One line per long-term memory file. cortex surfaces the top entries on boot.\n",
}


def init_store(store: Store) -> None:
    store.ensure()
    if not store.state.exists():
        store.state.write_text(TEMPLATES["state.md"], encoding="utf-8")
    if not store.memory_index.exists():
        store.memory_index.write_text(TEMPLATES["MEMORY.md"], encoding="utf-8")
    if not (store.home / "cortex.toml").exists():
        store.home.joinpath("cortex.toml").write_text(
            '# cortex config. mode = "standalone" | "vault"\nmode = "standalone"\nautosave_interval = 600\n',
            encoding="utf-8",
        )
    index(store)


# ───────────────────────────── hooks ──────────────────────────────────────────
# These back the plugin's SessionStart / Stop / SessionEnd hooks. They no-op
# cleanly when no store exists, so cortex never interferes with projects that
# haven't opted in (run `cortex init` to opt a project in).

def _save_reason() -> str:
    script = str(Path(__file__).resolve())
    return (
        "cortex auto-save: before this conversation ends, persist what matters — "
        "curated, not transcribed.\n"
        "1) Update the NOW section of .cortex/state.md with current priorities, active "
        "threads, and where to pick up next (replace stale items; keep it tight).\n"
        f'2) Run: python3 "{script}" save --title "<short title>" '
        '--summary "<2-5 sentence distilled summary of this session>"\n'
        "   (writes the session log + reindexes; an Obsidian note in vault mode).\n"
        "Keep it lean — this is durable working memory, not a full transcript."
    )


def _read_stdin_json() -> Dict[str, object]:
    try:
        return json.loads(sys.stdin.read() or "{}")
    except (json.JSONDecodeError, ValueError):
        return {}


def hook_session_start(store: Store) -> int:
    if not store.home.exists():
        return 0
    blob = emit_context(store)
    if blob.strip():
        print(json.dumps({
            "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": blob}
        }))
    return 0


def hook_stop(store: Store) -> int:
    data = _read_stdin_json()
    if not store.home.exists() or data.get("stop_hook_active"):
        return 0
    if not should_autosave(store):
        return 0
    # Stamp now so we nag at most once per interval even if Claude doesn't comply.
    store.last_autosave.write_text(str(_dt.datetime.now().timestamp()), encoding="utf-8")
    print(json.dumps({"decision": "block", "reason": _save_reason()}))
    return 0


def hook_session_end(store: Store) -> int:
    """Deterministic safety net — archive the transcript so nothing is ever lost."""
    if not store.home.exists():
        return 0
    data = _read_stdin_json()
    tpath = data.get("transcript_path")
    if isinstance(tpath, str) and tpath:
        src = Path(os.path.expanduser(tpath))
        if src.is_file():
            store.ensure()
            sid = str(data.get("session_id", _dt.datetime.now().strftime("%Y%m%d_%H%M%S")))[:40]
            dst = store.sessions / "_transcripts" / f"{sid}.jsonl"
            try:
                dst.write_bytes(src.read_bytes())
            except OSError:
                pass
    return 0


def stats(store: Store) -> Dict[str, object]:
    if not store.db_path.exists():
        return {"indexed": 0, "mode": store.cfg.mode}
    con = connect(store.db_path)
    docs = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    links = con.execute("SELECT COUNT(*) FROM links").fetchone()[0]
    con.close()
    return {"indexed": docs, "links": links, "mode": store.cfg.mode, "home": str(store.home)}


# ───────────────────────────── CLI ────────────────────────────────────────────


def _print_recall(results: List[Dict[str, object]], as_json: bool) -> None:
    if as_json:
        print(json.dumps(results, indent=2))
        return
    if not results:
        print("(no matches)")
        return
    for r in results:
        sc = f"  [{r['score']}]" if r.get("score") is not None else "  [link]"
        print(f"• {r['title']} ({r['type']}){sc}\n    {r['snippet']}\n    {r['path']}")


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="cortex", description="portable memory for Claude Code")
    p.add_argument("--home", help="store dir (overrides CORTEX_HOME / .cortex)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    pi = sub.add_parser("index")
    pi.add_argument("--rebuild", action="store_true")
    pr = sub.add_parser("recall")
    pr.add_argument("query", nargs="+")
    pr.add_argument("--k", type=int, default=8)
    pr.add_argument("--hop", action="store_true")
    pr.add_argument("--json", action="store_true")
    sub.add_parser("context")
    ps = sub.add_parser("save")
    ps.add_argument("--summary", default="")
    ps.add_argument("--title", default="")
    ps.add_argument("--tags", default="")
    ps.add_argument("--if-due", action="store_true", help="no-op unless autosave is due")
    sub.add_parser("stats")
    pv = sub.add_parser("serve")
    pv.add_argument("--port", type=int, default=7878)
    pu = sub.add_parser("ui")
    pu.add_argument("--port", type=int, default=7878)
    sub.add_parser("hook-session-start")
    sub.add_parser("hook-stop")
    sub.add_parser("hook-session-end")
    args = p.parse_args(argv)

    home = Path(args.home).resolve() if args.home else None
    cfg = load_config(home)
    store = Store(cfg)

    if args.cmd == "init":
        init_store(store)
        print(f"cortex initialised at {store.home} (mode={cfg.mode})")
    elif args.cmd == "index":
        print(json.dumps(index(store, rebuild=args.rebuild)))
    elif args.cmd == "recall":
        _print_recall(recall(store, " ".join(args.query), k=args.k, hop=args.hop), args.json)
    elif args.cmd == "context":
        sys.stdout.write(emit_context(store))
    elif args.cmd == "save":
        if args.if_due and not should_autosave(store):
            return 0
        summary = args.summary or sys.stdin.read()
        tags = [t.strip() for t in args.tags.split(",") if t.strip()]
        path = save(store, summary.strip() or "(no summary provided)", title=args.title, tags=tags)
        print(f"saved {path}")
    elif args.cmd == "stats":
        print(json.dumps(stats(store), indent=2))
    elif args.cmd in ("serve", "ui"):
        from cortex_server import serve  # type: ignore

        serve(store, port=args.port, open_browser=(args.cmd == "ui"))
    elif args.cmd == "hook-session-start":
        return hook_session_start(store)
    elif args.cmd == "hook-stop":
        return hook_stop(store)
    elif args.cmd == "hook-session-end":
        return hook_session_end(store)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
