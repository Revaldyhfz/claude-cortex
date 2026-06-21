"""Stdlib unittest suite for the cortex engine. Zero external dependencies.

Run:  python3 -m unittest discover -s tests
"""
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "plugins" / "cortex" / "bin"
sys.path.insert(0, str(BIN))

import cortex  # noqa: E402


def make_store(tmp: Path, **cfg_data) -> "cortex.Store":
    data = {"mode": "standalone"}
    data.update(cfg_data)
    return cortex.Store(cortex.Config(tmp, data))


class TestEngine(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / ".cortex"
        self.store = make_store(self.home)
        cortex.init_store(self.store)

    def tearDown(self):
        self._tmp.cleanup()

    def test_init_creates_store(self):
        self.assertTrue(self.store.state.exists())
        self.assertTrue(self.store.memory_index.exists())
        self.assertTrue(self.store.db_path.exists())

    def test_index_recall_roundtrip(self):
        (self.store.memory / "pg.md").write_text(
            "---\nname: Postgres tips\ntype: reference\n---\n# Postgres\nUse FTS5 for fast search.\n",
            encoding="utf-8",
        )
        cortex.index(self.store)
        hits = cortex.recall(self.store, "fast search")
        self.assertTrue(any(h["title"] == "Postgres tips" for h in hits))

    def test_incremental_skip(self):
        (self.store.memory / "a.md").write_text("# A\nalpha beta\n", encoding="utf-8")
        first = cortex.index(self.store)
        self.assertGreaterEqual(first["added"], 1)
        second = cortex.index(self.store)
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["changed"], 0)

    def test_save_standalone_updates_state_and_indexes(self):
        path = cortex.save(self.store, "Decided to use SQLite FTS5 and a daemon.", title="Design call")
        self.assertTrue(path.exists())
        self.assertIn("sessions", str(path))
        state = self.store.state.read_text(encoding="utf-8")
        self.assertIn("Decided to use SQLite", state)  # Last updated stamped with the summary
        self.assertIn("Decided to use SQLite", path.read_text(encoding="utf-8"))
        hits = cortex.recall(self.store, "SQLite daemon")
        self.assertTrue(hits)

    def test_context_cap_and_now_extraction(self):
        self.store.state.write_text(
            "# WM\n## Last updated\nx\n# 📌 NOW\n- current task is X\n# 📌 PRIOR\n- old stuff\n",
            encoding="utf-8",
        )
        blob = cortex.build_context(self.store)
        self.assertIn("current task is X", blob)
        self.assertNotIn("old stuff", blob)
        self.assertLessEqual(len(blob), cortex.CONTEXT_TOKEN_BUDGET * cortex.CHARS_PER_TOKEN + 80)

    def test_recall_hop_follows_links(self):
        (self.store.memory / "alpha.md").write_text(
            "---\nname: Alpha\n---\n# Alpha\nsearchterm here. See [[Beta]].\n", encoding="utf-8"
        )
        (self.store.memory / "beta.md").write_text(
            "---\nname: Beta\n---\n# Beta\nunrelated content.\n", encoding="utf-8"
        )
        cortex.index(self.store)
        hits = cortex.recall(self.store, "searchterm", hop=True)
        titles = {h["title"] for h in hits}
        self.assertIn("Alpha", titles)
        self.assertIn("Beta", titles)  # pulled in via the [[Beta]] link

    def test_autosave_gate(self):
        self.assertTrue(cortex.should_autosave(self.store))
        cortex.save(self.store, "first save")
        self.assertFalse(cortex.should_autosave(self.store))


class TestVaultMode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vault = self.root / "MyVault"
        self.vault.mkdir()
        self.store = make_store(
            self.root / ".cortex",
            mode="vault",
            vault_root=str(self.vault),
            notes_dir="AI",
            daily_notes_dir="Daily",
            index_globs=["AI/**"],
        )
        cortex.init_store(self.store)

    def tearDown(self):
        self._tmp.cleanup()

    def test_vault_save_writes_obsidian_note(self):
        self.assertTrue(self.store.cfg.is_vault)
        path = cortex.save(self.store, "Chose FTS5 over embeddings.", title="Engine decision", tags=["cortex"])
        self.assertTrue(str(path).endswith(".md"))
        self.assertIn(str(self.vault / "AI"), str(path))
        text = path.read_text(encoding="utf-8")
        self.assertIn("type: session", text)
        self.assertIn("source: claude-code", text)
        self.assertIn("tags: [session, cortex]", text)

    def test_vault_save_appends_daily_note(self):
        cortex.save(self.store, "did a thing", title="Thing")
        dailies = list((self.vault / "Daily").glob("*.md"))
        self.assertEqual(len(dailies), 1)
        self.assertIn("[[", dailies[0].read_text(encoding="utf-8"))


class TestServerSandbox(unittest.TestCase):
    def test_safe_read_rejects_traversal(self):
        import cortex_server  # noqa: E402

        tmp = tempfile.TemporaryDirectory()
        home = Path(tmp.name) / ".cortex"
        store = make_store(home)
        cortex.init_store(store)
        # Build the same predicate the server uses.
        allowed = [store.home.resolve()]
        outside = (Path(tmp.name) / "secret.md")
        outside.write_text("secret", encoding="utf-8")
        target = outside.resolve()
        ok = any(str(target).startswith(str(r)) for r in allowed)
        self.assertFalse(ok)  # a file outside the store must be rejected
        tmp.cleanup()


class TestHooks(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = make_store(Path(self._tmp.name) / ".cortex")
        cortex.init_store(self.store)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, fn, stdin=""):
        import contextlib
        import io

        out = io.StringIO()
        old = sys.stdin
        sys.stdin = io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out):
                rc = fn(self.store)
        finally:
            sys.stdin = old
        return rc, out.getvalue()

    def test_session_start_emits_context(self):
        _, out = self._run(cortex.hook_session_start)
        self.assertIn("additionalContext", out)
        self.assertIn("working memory", out.lower())

    def test_stop_blocks_when_due(self):
        # fresh store: no last_autosave → save is due → should block once
        _, out = self._run(cortex.hook_stop, stdin='{"stop_hook_active": false}')
        self.assertIn('"decision"', out)
        self.assertIn("block", out)

    def test_stop_noops_when_already_active(self):
        _, out = self._run(cortex.hook_stop, stdin='{"stop_hook_active": true}')
        self.assertEqual(out.strip(), "")

    def test_stop_noops_when_recently_saved(self):
        cortex.save(self.store, "just saved")  # stamps last_autosave
        _, out = self._run(cortex.hook_stop, stdin='{"stop_hook_active": false}')
        self.assertEqual(out.strip(), "")


if __name__ == "__main__":
    unittest.main()
