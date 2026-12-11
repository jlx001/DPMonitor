import os
import sqlite3
import tempfile
import unittest

import codex_db_sync as db_sync

MEMORIES_SQL = """
CREATE TABLE stage1_outputs (
    thread_id TEXT PRIMARY KEY,
    source_updated_at INTEGER NOT NULL,
    raw_memory TEXT NOT NULL,
    rollout_summary TEXT NOT NULL,
    generated_at INTEGER NOT NULL
)
"""

STATE_SQL = """
CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, updated_at_ms INTEGER);
CREATE TABLE project_roots (project_id TEXT, position INTEGER, path TEXT,
                            PRIMARY KEY (project_id, position));
CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT,
                      title TEXT, updated_at_ms INTEGER);
"""


def make_db(path, schema, inserts):
    conn = sqlite3.connect(path)
    conn.executescript(schema)
    for statement, rows in inserts:
        conn.executemany(statement, rows)
    conn.commit()
    conn.close()


def fetch(path, statement):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(statement).fetchall()
    finally:
        conn.close()


class DatabaseSyncTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.shared = os.path.join(root, "cloud", "codex-sync", "db")
        self.home_a = os.path.join(root, "home-a")
        self.home_b = os.path.join(root, "home-b")
        os.makedirs(self.home_a)
        os.makedirs(self.home_b)

    def _memories(self, home, table="stage1_outputs"):
        return os.path.join(home, "memories_1.sqlite")

    def _state(self, home):
        return os.path.join(home, "state_5.sqlite")

    def test_memory_row_flows_to_other_machine(self):
        make_db(self._memories(self.home_a), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 100, "用户偏好 PySide6", "摘要", 100)]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        make_db(self._memories(self.home_b), MEMORIES_SQL, [])
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        rows = fetch(self._memories(self.home_b),
                     "select thread_id, raw_memory from stage1_outputs")
        self.assertEqual(rows, [("t1", "用户偏好 PySide6")])

    def test_newer_memory_on_b_wins_and_is_idempotent(self):
        make_db(self._memories(self.home_a), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 100, "old", "s", 100)]),
        ])
        make_db(self._memories(self.home_b), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 200, "new", "s", 200)]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        self.assertEqual(
            fetch(self._memories(self.home_a),
                  "select raw_memory from stage1_outputs")[0][0], "new")
        # Converged: nothing is rewritten on the next pass.
        again = db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        self.assertEqual(again["stage1_outputs"]["imported"], 0)
        self.assertEqual(again["stage1_outputs"]["pushed"], 0)

    def test_older_remote_row_never_overwrites_newer_local(self):
        # A holds the newer memory; B keeps a stale copy of the same thread.
        make_db(self._memories(self.home_a), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 200, "local-newer", "s", 500)]),
        ])
        make_db(self._memories(self.home_b), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 100, "stale", "s", 100)]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        self.assertEqual(
            fetch(self._memories(self.home_b),
                  "select raw_memory from stage1_outputs")[0][0],
            "local-newer")
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        self.assertEqual(
            fetch(self._memories(self.home_a),
                  "select raw_memory from stage1_outputs")[0][0],
            "local-newer")

    def test_paths_inside_other_home_are_rewritten(self):
        rollout_a = os.path.join(self.home_a, "sessions", "2026", "01",
                                 "r.jsonl")
        make_db(self._state(self.home_a), STATE_SQL, [
            ("INSERT INTO threads VALUES (?,?,?,?,?)",
             [("th1", rollout_a, r"D:\Code\proj", "标题", 100)]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        make_db(self._state(self.home_b), STATE_SQL, [])
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        rollout = fetch(self._state(self.home_b),
                        "select rollout_path from threads")[0][0]
        self.assertTrue(rollout.startswith(self.home_b))
        self.assertTrue(rollout.endswith("r.jsonl"))
        # Project directories are shared paths, not Codex home paths.
        self.assertEqual(
            fetch(self._state(self.home_b), "select cwd from threads")[0][0],
            r"D:\Code\proj")

    def test_project_roots_are_not_overwritten_across_machines(self):
        make_db(self._state(self.home_a), STATE_SQL, [
            ("INSERT INTO project_roots VALUES (?,?,?)",
             [("p1", 0, r"D:\Work")]),
        ])
        make_db(self._state(self.home_b), STATE_SQL, [
            ("INSERT INTO project_roots VALUES (?,?,?)",
             [("p1", 0, r"D:\Work")]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        self.assertEqual(
            fetch(self._state(self.home_b), "select path from project_roots")[0][0],
            r"D:\Work")

    def test_missing_local_database_is_skipped(self):
        make_db(self._memories(self.home_a), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 100, "m", "s", 100)]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        stats = db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        self.assertIn("skipped", stats["stage1_outputs"])
        self.assertFalse(os.path.isfile(self._memories(self.home_b)))

    def test_schema_drift_writes_only_known_columns(self):
        make_db(self._memories(self.home_a), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 100, "m", "s", 100)]),
        ])
        db_sync.merge_databases(self.home_a, self.shared, "pc-a")
        # Machine B runs an older Codex with fewer columns.
        make_db(self._memories(self.home_b), """
            CREATE TABLE stage1_outputs (
                thread_id TEXT PRIMARY KEY, raw_memory TEXT, generated_at INTEGER)
        """, [])
        db_sync.merge_databases(self.home_b, self.shared, "pc-b")
        self.assertEqual(
            fetch(self._memories(self.home_b),
                  "select thread_id, raw_memory from stage1_outputs"),
            [("t1", "m")])

    def test_push_and_pull_are_one_way(self):
        make_db(self._memories(self.home_a), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t1", 100, "m", "s", 100)]),
        ])
        db_sync.export_databases(self.home_a, self.shared, "pc-a")
        make_db(self._memories(self.home_b), MEMORIES_SQL, [
            ("INSERT INTO stage1_outputs VALUES (?,?,?,?,?)",
             [("t2", 100, "b-only", "s", 100)]),
        ])
        db_sync.import_databases(self.home_b, self.shared, "pc-b")
        self.assertEqual(
            len(fetch(self._memories(self.home_b),
                      "select thread_id from stage1_outputs")), 2)
        # Pull must not export B's rows back into the folder snapshot.
        meta, rows = db_sync.read_snapshot(
            os.path.join(self.shared, db_sync.snapshot_name(db_sync.TABLES[0])))
        self.assertNotIn(db_sync._key(db_sync.TABLES[0], {"thread_id": "t2"}),
                         rows)


if __name__ == "__main__":
    unittest.main()
