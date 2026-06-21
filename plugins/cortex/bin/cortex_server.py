#!/usr/bin/env python3
"""cortex_server — the local 'cosmos' GUI + warm daemon.

A tiny stdlib http.server that serves a single self-contained page plus JSON
endpoints over the precomputed artifacts (graph.json, context.cache) and a live
FTS5 search. Localhost-only and path-sandboxed. No external dependencies.

Kept separate from cortex.py so the engine stays focused; it depends only on the
store's paths (duck-typed), not on importing the engine module.
"""
from __future__ import annotations

import json
import re
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

UI_HTML = Path(__file__).resolve().parent.parent / "ui" / "index.html"


def _fts_query(q: str) -> str:
    terms = re.findall(r"[\w']+", q)
    return " OR ".join(f'"{t}"*' for t in terms) if terms else q


def serve(store, port: int = 7878, open_browser: bool = False) -> None:
    allowed_roots = [store.home.resolve()]
    vault = getattr(store.cfg, "vault_root", None)
    if vault:
        allowed_roots.append(Path(vault).resolve())

    def search(q: str, k: int = 12):
        if not store.db_path.exists():
            return []
        con = sqlite3.connect(str(store.db_path))
        try:
            rows = con.execute(
                "SELECT path, type, title, snippet(docs, 3, '<b>', '</b>', ' … ', 14), "
                "bm25(docs, 5.0, 5.0, 2.0, 1.0) FROM docs WHERE docs MATCH ? ORDER BY 5 LIMIT ?",
                (_fts_query(q), k),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            con.close()
        return [{"path": r[0], "type": r[1], "title": r[2], "snippet": r[3]} for r in rows]

    def safe_read(raw_path: str):
        target = Path(raw_path).resolve()
        if not any(str(target).startswith(str(root)) for root in allowed_roots):
            return None
        if target.is_file() and target.suffix == ".md":
            return target.read_text(encoding="utf-8", errors="replace")
        return None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):  # silence
            pass

        def _send(self, body: bytes, ctype: str, code: int = 200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if u.path == "/":
                if UI_HTML.exists():
                    self._send(UI_HTML.read_bytes(), "text/html; charset=utf-8")
                else:
                    self._send(b"cortex UI missing", "text/plain", 500)
            elif u.path == "/graph":
                data = store.graph_cache.read_bytes() if store.graph_cache.exists() else b'{"nodes":[],"edges":[]}'
                self._send(data, "application/json")
            elif u.path == "/context":
                data = store.context_cache.read_bytes() if store.context_cache.exists() else b""
                self._send(data, "text/plain; charset=utf-8")
            elif u.path == "/search":
                self._send(json.dumps(search(qs.get("q", [""])[0])).encode(), "application/json")
            elif u.path == "/file":
                content = safe_read(qs.get("path", [""])[0])
                if content is None:
                    self._send(b"not found", "text/plain", 404)
                else:
                    self._send(content.encode("utf-8"), "text/plain; charset=utf-8")
            else:
                self._send(b"not found", "text/plain", 404)

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"cortex cosmos → {url}  (Ctrl-C to stop)")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
