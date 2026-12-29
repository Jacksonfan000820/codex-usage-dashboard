import sqlite3
import tempfile
import unittest
from pathlib import Path

from projects import describe, main_index


class ProjectTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.db = self.home / "state_10.sqlite"
        self.con = sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.con.executescript("""
            CREATE TABLE threads(id, name, model, project_id, cwd, title DEFAULT 'NEVER_RETURN');
            CREATE TABLE projects(id, name);
            CREATE TABLE project_roots(project_id, path);
            CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id);
            INSERT INTO projects VALUES ('p1', '根项目'), ('p2', '子项目'), ('p3', '子项目');
        """)
        self.con.executemany("INSERT INTO project_roots VALUES (?,?)",
                             [("p1", "C:\\"), ("p2", "C:\\中文\\Root\\"),
                              ("p3", "\\\\server\\share\\nested")])

    def labels(self, *rows):
        self.con.executemany("INSERT INTO threads(id,name,model,project_id,cwd) VALUES (?,?,?,?,?)", rows)
        self.con.commit()
        before = self.db.read_bytes()
        result = describe(self.home, [r[0] for r in rows])
        self.assertEqual(before, self.db.read_bytes())
        self.assertNotIn("NEVER_RETURN", str(result))
        return result

    def test_project_id_then_longest_directory_match(self):
        result = self.labels(("a", "会话", "", "p1", "C:/中文/Root"),
                             ("b", "", "", None, r"\\?\c:\中文\ROOT\work"),
                             ("c", "", "", None, "C:/中文/root"),
                             ("d", "", "", None, "C:/中文/RootPlus/child"),
                             ("e", "", "", None, r"\\?\UNC\SERVER\share\nested\folder"))
        self.assertEqual([r["project"] for r in result.values()], ["根项目", "子项目", "子项目", "根项目", "子项目"])
        self.assertEqual(result["b"]["projectKey"], result["c"]["projectKey"])
        self.assertNotEqual(result["b"]["projectKey"], result["e"]["projectKey"])
        self.assertNotIn("\\", str(result))

    def test_unlisted_parent_and_unnamed_child(self):
        parent = "parent-123456789012"
        self.con.execute("INSERT INTO threads (id,name,project_id) VALUES (?, '已命名会话','p2')", (parent,))
        self.con.executemany("INSERT INTO thread_spawn_edges VALUES (?,?)", [(parent, "worker"), (parent, "review")])
        result = self.labels(("worker", None, "", None, ""), ("review", None, "codex-auto-review", None, ""))
        self.assertEqual(result["worker"]["parent"], "123456789012")
        self.assertEqual(result["review"]["project"], "子项目")
        self.assertIn("已命名会话 · 子任务", result["worker"]["name"])
        self.assertIn("自动审查", result["review"]["name"])

    def test_partial_schema_fallback_and_privacy(self):
        self.con.executescript("DROP TABLE projects; DROP TABLE project_roots; DROP TABLE thread_spawn_edges;")
        result = self.labels(("a", "a\nb", "", None, r"D:\这里\工作"),
                             ("b", "x"*91, "", None, r"D:\其他\工作"),
                             ("c", None, "", None, None))
        self.assertEqual([r["name"] for r in result.values()], ["", "", ""])
        self.assertEqual([r["project"] for r in result.values()], ["工作", "工作", "未归类"])
        self.assertNotEqual(result["a"]["projectKey"], result["b"]["projectKey"])
        self.assertEqual(describe(self.home / "missing", ["t"])["t"]["project"], "未归类")

    def test_main_index_excludes_non_main_and_returns_only_display_fields(self):
        self.con.executescript("""
            ALTER TABLE threads ADD COLUMN archived INTEGER DEFAULT 0;
            ALTER TABLE threads ADD COLUMN source TEXT DEFAULT 'vscode';
            ALTER TABLE threads ADD COLUMN updated_at INTEGER DEFAULT 100;
            ALTER TABLE threads ADD COLUMN reasoning_effort;
            ALTER TABLE threads ADD COLUMN agent_role;
            ALTER TABLE threads ADD COLUMN agent_path;
            ALTER TABLE threads ADD COLUMN attached_thread_parent_id;
            ALTER TABLE threads ADD COLUMN thread_source;
            INSERT INTO threads(id,name,model,project_id,reasoning_effort) VALUES
                ('private-abcdefabcd01','  任务  ','gpt-6.3-astra','p1','high');
            INSERT INTO threads(id,source,updated_at,name,model,reasoning_effort,cwd) VALUES
                ('private-abcdefabcd02','cli',300,'多行'||char(10)||'信息','private/path','bad/effort','D:/private/工作');
            INSERT INTO threads(id,source) VALUES ('source-object','{"subagent":{}}'), ('source-other','other');
            INSERT INTO threads(id,model) VALUES ('auto-review-id','codex-auto-review'),('spawned-task','gpt-6-luna');
            INSERT INTO threads(id,archived) VALUES ('archived-task',1);
            INSERT INTO threads(id,agent_path) VALUES ('worker-agent-path','/agent');
            INSERT INTO threads(id,agent_role) VALUES ('worker-agent-role','worker');
            INSERT INTO threads(id,attached_thread_parent_id) VALUES ('attached-task','abc');
            INSERT INTO threads(id,attached_thread_parent_id,thread_source,updated_at)
                VALUES ('linked-abcdefabcd03','abc','user',80);
            INSERT INTO thread_spawn_edges VALUES ('parent','spawned-task');
            INSERT INTO threads(id) VALUES ('a-123456789012'), ('b-123456789012');
        """)
        before = self.db.read_bytes()
        rows = main_index(self.home)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual([r["key"] for r in rows], ["abcdefabcd02", "abcdefabcd01", "abcdefabcd03"])
        self.assertNotIn("private", str(rows))
        self.assertNotIn("NEVER_RETURN", str(rows))
        self.assertEqual(set(rows[0]), {"key", "project", "projectKey", "name", "currentModel", "effort", "updated"})
        self.assertEqual([rows[0][k] for k in ("project", "name", "currentModel", "effort", "updated")],
                         ["工作", "", "", "", 300])
        self.assertEqual([rows[1][k] for k in ("project", "name", "currentModel", "effort", "updated")],
                         ["根项目", "任务", "gpt-6.3-astra", "high", 100])

    def test_main_index_missing_partial_empty_and_locked(self):
        self.assertIsNone(main_index(self.home / "missing"))
        self.assertIsNone(main_index(self.home))
        (self.home / "state_9.sqlite").write_bytes(b"not the active index")
        self.con.executescript("""
            DROP TABLE threads;
            DROP TABLE projects;
            DROP TABLE project_roots;
            DROP TABLE thread_spawn_edges;
            CREATE TABLE threads(id, source, archived, updated_at);
        """)
        self.assertEqual(main_index(self.home), [])
        self.con.execute("INSERT INTO threads VALUES ('a1234567890b','exec',0,42)")
        self.con.commit()
        self.assertEqual(main_index(self.home), [dict(key="a1234567890b", name="", project="未归类",
                                                      projectKey="unknown", currentModel="", effort="", updated=42)])
        self.con.execute("BEGIN EXCLUSIVE")
        self.assertIsNone(main_index(self.home))
        self.con.rollback()
