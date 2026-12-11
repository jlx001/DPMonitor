import os
import tempfile
import unittest

from codex_sync import SyncEngine, list_rel_files


def write(path, text, mtime=None):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class SyncEngineTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.shared = os.path.join(root, "cloud")
        self.home_a = os.path.join(root, "home-a")
        self.home_b = os.path.join(root, "home-b")
        self.state_a = os.path.join(root, "state-a.json")
        self.state_b = os.path.join(root, "state-b.json")
        self.a = self._engine(self.home_a, self.state_a, "pc-a")
        self.b = self._engine(self.home_b, self.state_b, "pc-b")
        write(os.path.join(self.home_a, "config.toml"),
              'model = "m1"\n', mtime=1_000)
        write(os.path.join(self.home_a, "AGENTS.md"), "# agents\n", mtime=1_000)
        write(os.path.join(self.home_a, "history.jsonl"),
              '{"cmd":"ls"}\n', mtime=1_000)
        write(os.path.join(self.home_a, "sessions/2026/01/01/rollout-1.jsonl"),
              '{"turn":1}\n', mtime=1_000)
        write(os.path.join(self.home_a, "session_index.jsonl"),
              '{"id":"s1"}\n', mtime=1_000)
        # Never synced: credentials and machine-local databases.
        write(os.path.join(self.home_a, "auth.json"), '{"key":"secret"}\n')
        write(os.path.join(self.home_a, "state_5.sqlite"), "db")

    def _engine(self, home, state_path, host):
        return SyncEngine(self.shared, home=home, state_path=state_path,
                          host_name=host)

    # -- basics ---------------------------------------------------------
    def test_first_merge_pushes_whitelist_only(self):
        stats = self.a.merge()
        self.assertEqual(stats["pushed"] + stats["merged"], 5)
        self.assertEqual(stats["errors"], [])
        root = os.path.join(self.shared, "codex-sync")
        self.assertTrue(os.path.isfile(
            os.path.join(root, "sessions/2026/01/01/rollout-1.jsonl")))
        self.assertFalse(os.path.exists(os.path.join(root, "auth.json")))
        self.assertFalse(os.path.exists(os.path.join(root, "state_5.sqlite")))

    def test_second_machine_pulls_everything(self):
        self.a.merge()
        stats = self.b.merge()
        self.assertEqual(stats["pulled"] + stats["merged"], 5)
        self.assertEqual(read(os.path.join(self.home_b, "config.toml")),
                         'model = "m1"\n')
        self.assertTrue(os.path.isfile(
            os.path.join(self.home_b, "sessions/2026/01/01/rollout-1.jsonl")))

    def test_edit_on_b_flows_back_to_a(self):
        self.a.merge()
        self.b.merge()
        write(os.path.join(self.home_b, "config.toml"),
              'model = "m2"\n', mtime=2_000)
        self.b.merge()
        stats = self.a.merge()
        self.assertEqual(stats["pulled"], 1)
        self.assertEqual(read(os.path.join(self.home_a, "config.toml")),
                         'model = "m2"\n')

    # -- conflicts ------------------------------------------------------
    def test_newer_side_wins_and_loser_is_stashed(self):
        self.a.merge()
        self.b.merge()
        write(os.path.join(self.home_a, "config.toml"),
              'model = "from-a"\n', mtime=2_000)
        self.a.merge()  # remote still equals the base version -> plain push
        write(os.path.join(self.home_b, "config.toml"),
              'model = "from-b"\n', mtime=3_000)
        stats_b = self.b.merge()
        self.assertEqual(stats_b["conflicts"], ["config.toml"])
        stats_a = self.a.merge()
        self.assertEqual(read(os.path.join(self.home_a, "config.toml")),
                         'model = "from-b"\n')
        self.assertEqual(read(os.path.join(self.home_b, "config.toml")),
                         'model = "from-b"\n')
        conflict_root = os.path.join(self.shared, "codex-sync", "conflicts")
        backups = os.listdir(conflict_root)
        self.assertEqual(len(backups), 1)
        self.assertEqual(read(os.path.join(conflict_root, backups[0])),
                         'model = "from-a"\n')

    def test_same_content_on_both_sides_is_not_a_conflict(self):
        self.a.merge()
        self.b.merge()
        write(os.path.join(self.home_b, "AGENTS.md"), "# agents\n",
              mtime=5_000)
        stats = self.b.merge()
        self.assertEqual(stats["conflicts"], [])

    # -- deletions ------------------------------------------------------
    def test_delete_propagates_in_both_directions(self):
        self.a.merge()
        self.b.merge()
        session = os.path.join(self.home_a,
                               "sessions/2026/01/01/rollout-1.jsonl")
        os.remove(session)
        stats_a = self.a.merge()
        self.assertEqual(stats_a["removed"], 1)
        self.assertFalse(os.path.exists(os.path.join(
            self.shared, "codex-sync", "sessions/2026/01/01/rollout-1.jsonl")))
        self.b.merge()
        self.assertFalse(os.path.exists(os.path.join(
            self.home_b, "sessions/2026/01/01/rollout-1.jsonl")))

    # -- append-only indexes --------------------------------------------
    def test_session_index_is_union_merged(self):
        self.a.merge()
        self.b.merge()
        write(os.path.join(self.home_a, "session_index.jsonl"),
              '{"id":"s1"}\n{"id":"a-only"}\n', mtime=2_000)
        write(os.path.join(self.home_b, "session_index.jsonl"),
              '{"id":"s1"}\n{"id":"b-only"}\n', mtime=3_000)
        self.a.merge()
        self.b.merge()
        self.a.merge()
        lines = set(read(os.path.join(self.home_a,
                                      "session_index.jsonl")).splitlines())
        self.assertIn('{"id":"a-only"}', lines)
        self.assertIn('{"id":"b-only"}', lines)
        self.assertEqual(
            read(os.path.join(self.home_b, "session_index.jsonl")),
            read(os.path.join(self.home_a, "session_index.jsonl")))
        # Converged content must not be rewritten again on the next pass.
        self.assertEqual(self.b.merge()["merged"], 0)

    # -- explicit one-way runs -------------------------------------------
    def test_push_then_pull_copies_home(self):
        self.a.push()
        stats = self.b.pull()
        self.assertEqual(stats["pulled"] + stats["merged"], 5)
        self.assertEqual(read(os.path.join(self.home_b, "AGENTS.md")),
                         "# agents\n")

    # -- status ---------------------------------------------------------
    def test_status_reports_counts_and_folder(self):
        self.a.merge()
        status = self.a.status()
        self.assertTrue(status["exists"])
        self.assertEqual(status["files"], 5)
        self.assertEqual(status["local_files"], 5)
        self.assertEqual(status["host"], "pc-a")
        self.assertTrue(status["last_sync"])
        self.assertEqual(status["conflicts"], 0)
        self.assertEqual(status["codex_home"], self.home_a)

    def test_empty_dir_raises(self):
        engine = SyncEngine("", home=self.home_a, state_path=self.state_a)
        with self.assertRaises(ValueError):
            engine.merge()

    def test_memory_rows_ride_along_with_the_files(self):
        import sqlite3
        db_path = os.path.join(self.home_a, "memories_1.sqlite")
        conn = sqlite3.connect(db_path)
        conn.executescript(
            "create table stage1_outputs (thread_id text primary key,"
            " raw_memory text, generated_at integer)")
        conn.execute("insert into stage1_outputs values ('t1','记忆',100)")
        conn.commit()
        conn.close()
        # The other machine already ran Codex, so its own database exists.
        os.makedirs(self.home_b, exist_ok=True)
        conn = sqlite3.connect(os.path.join(self.home_b,
                                            "memories_1.sqlite"))
        conn.executescript(
            "create table stage1_outputs (thread_id text primary key,"
            " raw_memory text, generated_at integer)")
        conn.commit()
        conn.close()
        self.a.merge()
        stats = self.b.merge()
        self.assertEqual(stats["db"]["stage1_outputs"]["imported"], 1)
        self.assertEqual(self.a.status()["memories"], 1)
        self.assertEqual(self.b.status()["memories"], 1)

    def test_hidden_skill_folder_is_synced_but_git_is_not(self):
        write(os.path.join(self.home_a, "skills/.system/SKILL.md"), "s\n")
        write(os.path.join(self.home_a, "skills/.git/config"), "git\n")
        write(os.path.join(self.home_a, "skills/tmp/scratch.log"), "x\n")
        rels = list_rel_files(self.home_a)
        self.assertIn("skills/.system/SKILL.md", rels)
        self.assertNotIn("skills/.git/config", rels)
        self.assertNotIn("skills/tmp/scratch.log", rels)


if __name__ == "__main__":
    unittest.main()
