"""Synthetic, isolated conversation management tests."""
import http.client
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import app
from naming import ArchiveDisabled, Names
import projects


SID = "11111111-1111-7111-8111-111111111123"
TASK = "11111111-1111-7111-8111-111111111124"
FOLDER = "11111111-1111-7111-8111-111111111125"


class NameTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.db = sqlite3.connect(self.home / "state_1.sqlite")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE projects(id,name);
            CREATE TABLE project_roots(project_id,path);
            CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id);
            CREATE TABLE threads(id, name, source DEFAULT 'vscode', archived DEFAULT 0,
                                 cwd, project_id, updated_at DEFAULT 1740000000, agent_role, first_user_message);
            INSERT INTO projects VALUES ('p1','代码示例'),('p2','空分组');
        """)
        self.db.executemany("INSERT INTO threads(id, name, cwd, project_id, first_user_message) VALUES(?,?,?,?,?)", [
            (SID, None, "C:/Demo", "p1", "排查网页错误，private-text"),
            (TASK, None, "C:/Demo", "p1", "private-task"),
            (FOLDER, "界面测试", "C:/Local/Example", None, "private-elsewhere"),
        ])
        self.db.execute("INSERT INTO thread_spawn_edges VALUES(?,?)", (SID, TASK))
        self.db.commit()
        self.state = self.home / "local" / "test.json"
        self.manager = Names(self.home, self.state, allow_rename=True)

    def prepare(self, kind="thread", key=SID[-12:]):
        result = self.manager.perform("prepare-name", dict(kind=kind, key=key))
        self.assertTrue(result["ok"])
        return result["ticket"]

    def test_suggestion_is_explicit_and_does_not_disclose_messages(self):
        with patch("naming.suggest_thread", return_value="排查网页界面") as suggest, patch("model_switch.rpc") as rpc:
            catalog = self.manager.catalog()
            self.assertEqual(len(catalog["threads"]), 2)
            self.assertEqual(len(catalog["projects"]), 3)
            self.assertNotIn("private-", str(catalog))
            self.assertNotIn(SID, str(catalog))
            ticket = self.prepare()
            suggest.assert_not_called()
            result = self.manager.perform("suggest-name", dict(ticket=ticket))
            self.assertEqual(result, dict(ok=True, suggestion="排查网页界面"))
            suggest.assert_called_once()
            rpc.assert_not_called()
            self.assertFalse(self.state.parent.exists())
            self.assertFalse(self.manager.perform("suggest-name", dict(ticket=self.prepare(key=FOLDER[-12:])))["ok"])
            suggest.assert_called_once()

    def test_open_validated_uuid_and_skip_subtasks_archived_and_forged(self):
        with patch.object(os, "startfile", create=True) as launch:
            for bad in ("file:///a", "abc", TASK[-12:], "a"*12):
                self.assertFalse(self.manager.perform("open-thread", dict(key=bad))["ok"])
            with self.assertRaises(ValueError):
                self.manager.perform("open-thread", dict(key=SID[-12:], path="ignore"))
            self.assertTrue(self.manager.perform("open-thread", dict(key=SID[-12:]))["ok"])
            self.db.execute("UPDATE threads SET archived=1 WHERE id=?", (SID,))
            self.db.commit()
            self.assertFalse(self.manager.perform("open-thread", dict(key=SID[-12:]))["ok"])
            launch.assert_called_once_with("codex://threads/" + SID)

    @unittest.skipIf(hasattr(os, "startfile"), "The Windows opener is covered separately")
    def test_open_mac_uses_registered_codex_application(self):
        with patch("naming.sys.platform", "darwin"), patch("naming.subprocess.run") as launch:
            self.assertTrue(self.manager.perform("open-thread", dict(key=SID[-12:]))["ok"])
            launch.assert_called_once_with(["/usr/bin/open", "-b", "com.openai.codex", f"codex://threads/{SID}"],
                                           check=True, timeout=5, capture_output=True)

    def test_archive_permissions_and_targets(self):
        self.db.execute("UPDATE threads SET archived=1 WHERE id IN (?,?)", (SID,TASK))
        self.db.commit()
        body = dict(keys=[SID[-12:]], archived=False)
        self.assertEqual([row["key"] for row in self.manager.catalog()["archivedThreads"]], [SID[-12:]])
        with self.assertRaises(ArchiveDisabled):
            self.manager.perform("prepare-archive", body)
        self.manager = Names(self.home, self.state, allow_archive=True)
        renamed = self.manager.perform("prepare-name", dict(kind="thread", key=FOLDER[-12:]))
        self.assertFalse(renamed["writable"])
        with patch("model_switch.rpc") as rpc:
            self.assertTrue(self.manager.perform("prepare-archive", body)["ok"])
            self.assertFalse(self.manager.perform("prepare-archive", dict(keys=[TASK[-12:]], archived=False))["ok"])
            self.assertFalse(self.manager.perform("prepare-archive", dict(keys=[SID[-12:]], archived=True))["ok"])
            with self.assertRaises(ValueError):
                self.manager.perform("prepare-archive", dict(keys=[SID[-12:]]*2, archived=False))
            rpc.assert_not_called()

    def test_archive_and_restore_only_report_verified_state(self):
        self.manager = Names(self.home, self.state, allow_archive=True)
        session = self.home / "sessions" / f"rollout-demo-{SID}.jsonl"
        archived = self.home / "archived_sessions" / session.name
        session.parent.mkdir()
        archived.parent.mkdir()
        session.write_text("")
        calls = []

        def client(method, params):
            calls.append(method)
            self.assertEqual(params["threadId"], SID)
            if method == "thread/read":
                self.assertFalse(params["includeTurns"])
                return {"thread": {"id": SID, "status": {"type": "idle"},
                                   "path": str(archived if archived.exists() else session)}}
            if method == "thread/archive":
                session.rename(archived)
            elif method == "thread/unarchive":
                archived.rename(session)
            else:
                self.fail(method)
            self.db.execute("UPDATE threads SET archived=? WHERE id=?", (archived.exists(), SID))
            self.db.commit()
            return {}

        with patch("model_switch.rpc", side_effect=lambda work: work(client)):
            for goal in (True, False):
                result = self.manager.perform("prepare-archive", dict(keys=[SID[-12:]], archived=goal))
                body = dict(ticket=result["tickets"][SID[-12:]], confirm=True)
                self.assertEqual(self.manager.perform("archive", body), dict(ok=True, archived=goal))
                self.assertFalse(self.manager.perform("archive", body)["ok"])
        self.assertEqual(calls, ["thread/read", "thread/archive", "thread/read",
                                 "thread/read", "thread/unarchive", "thread/read"])

    def test_archive_leaves_active_thread_alone_and_reports_missing_readback(self):
        self.manager = Names(self.home, self.state, allow_archive=True)
        session = self.home / "sessions" / f"rollout-demo-{SID}.jsonl"
        session.parent.mkdir()
        session.write_text("")
        calls = []

        def client(method, _):
            calls.append(method)
            return {"thread": {"id": SID, "status": {"type": status}, "path": str(session)}}

        with patch("model_switch.rpc", side_effect=lambda work: work(client)):
            for status, expected_calls in (("active", 1), ("idle", 3)):
                calls.clear()
                result = self.manager.perform("prepare-archive", dict(keys=[SID[-12:]], archived=True))
                result = self.manager.perform("archive", dict(ticket=result["tickets"][SID[-12:]], confirm=True))
                self.assertFalse(result["ok"])
                self.assertEqual(len(calls), expected_calls)

    def test_preview_only_requested_unnamed_mains(self):
        keys = [sid[-12:] for sid in (SID, FOLDER, TASK, SID)]
        with patch("model_switch.rpc") as rpc:
            result = self.manager.perform("preview-names", dict(keys=keys))
            self.assertEqual(result, {"ok": True, "suggestions": {SID[-12:]: "排查网页界面"}})
            self.assertFalse(self.manager.tickets)
            self.assertFalse(self.state.parent.exists())
            self.assertFalse(next(t["name"] for t in self.manager.catalog()["threads"] if t["key"] == SID[-12:]))
            rpc.assert_not_called()
            with self.assertRaises(ValueError):
                self.manager.perform("preview-names", dict(keys=keys*20))

    def test_public_default_denies_native_rename_even_with_a_preview_ticket(self):
        for switch in (False, True):
            with self.subTest(allow_switch=switch), app.create_server(
                    self.home, port=0, state=self.state, allow_switch=switch) as server:
                thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
                thread.start()

                def post(action, **payload):
                    conn = http.client.HTTPConnection(*server.server_address, timeout=3)
                    try:
                        conn.request("POST", "/api/"+action, body=json.dumps(payload), headers={
                            "Origin": f"http://127.0.0.1:{server.server_port}",
                            "X-Codex-Dashboard": "1", "Content-Type": "application/json"})
                        response = conn.getresponse()
                        return response.status, json.loads(response.read() or "{}")
                    finally:
                        conn.close()
                try:
                    with patch("model_switch.rpc") as rpc:
                        for kind, key in (("thread", SID[-12:]), ("project", projects._key("p","p1"))):
                            status, prepared = post("prepare-name", kind=kind, key=key)
                            self.assertEqual(status, 200)
                            self.assertFalse(prepared["writable"])
                            if kind == "thread":
                                _, suggestion = post("suggest-name", ticket=prepared["ticket"])
                                self.assertEqual(suggestion, {"ok": True, "suggestion": "排查网页界面"})
                            status, _ = post("rename", ticket=prepared["ticket"], name="改名", confirm=True)
                            self.assertEqual(status, 403)
                        for action, args in (("prepare-archive", dict(keys=[SID[-12:]], archived=True)),
                                             ("archive", dict(ticket="example", confirm=True))):
                            self.assertEqual(post(action, **args)[0], 403)
                        rpc.assert_not_called()
                finally:
                    server.shutdown()
                    thread.join(2)

    def test_rename_permission_is_independent_of_model_switch(self):
        with app.create_server(self.home, port=0, state=self.state, allow_rename=True) as server:
            names = server.board.names
            self.assertFalse(server.board.allow_switch)
            prepared = names.perform("prepare-name", dict(kind="thread", key=SID[-12:]))
            self.assertTrue(prepared["writable"])
            with patch("naming._sync") as sync:
                self.assertTrue(names.perform("rename", dict(
                    ticket=prepared["ticket"], name="测试名称", confirm=True))["ok"])
                sync.assert_called_once_with("thread", SID, "", "测试名称")

    def test_ticket_replay_conflict_and_input_guards(self):
        ticket = self.prepare()
        with patch("model_switch.rpc") as rpc:
            for target in ["", "\n", "bad\nname", 1, "x"*65]:
                with self.assertRaises(ValueError):
                    self.manager.perform("rename", dict(ticket=ticket, name=target, confirm=True))
            with self.assertRaises(ValueError):
                self.manager.perform("rename", dict(ticket=ticket, name="新名称"))
            self.db.execute("UPDATE threads SET name='已修改' WHERE id=?", (SID,))
            self.db.commit()
            body = dict(ticket=ticket, name="新名称", confirm=True)
            self.assertFalse(self.manager.perform("rename", body)["ok"])
            self.assertFalse(self.manager.perform("rename", body)["ok"])
            body["ticket"] = self.prepare()
            with patch("naming.time.monotonic", return_value=10**11):
                self.assertFalse(self.manager.perform("rename", body)["ok"])
            rpc.assert_not_called()

    def test_client_changes_name_only_and_verifies_both_kinds(self):
        for kind, key, identity, before in (("thread", SID[-12:], SID, None),
                                           ("project", projects._key("p","p1"), "p1", "代码示例")):
            calls = []
            field = kind + "Id"
            def exchange(call):
                def rpc(method, params):
                    calls.append((method,params))
                    if method.endswith("/read"):
                        return {kind: dict(id=identity, name=before if len(calls)==1 else "新名称")}
                    return {}
                return call(rpc)
            with patch("model_switch.rpc", side_effect=exchange):
                body = dict(ticket=self.prepare(kind,key), name="新名称", confirm=True)
                self.assertTrue(self.manager.perform("rename",body)["ok"])
                self.assertFalse(self.manager.perform("rename",body)["ok"])
            endpoint = "thread/name/set" if kind=="thread" else "project/update"
            self.assertEqual([m for m,_ in calls],[kind+"/read", endpoint, kind+"/read"])
            self.assertEqual(calls[1][1], {field:identity, "name":"新名称"})
            if kind=="thread":
                self.assertFalse(calls[0][1]["includeTurns"])

    def test_unconfirmed_readback_never_reports_success(self):
        def exchange(apply):
            return apply(lambda method, args: {"thread":dict(id=SID, name=None)})
        with patch("model_switch.rpc",side_effect=exchange):
            body = dict(ticket=self.prepare(), name="新名称", confirm=True)
            self.assertFalse(self.manager.perform("rename",body)["ok"])

    def test_unregistered_folder_is_local_and_persists(self):
        self.manager = Names(self.home, self.state)
        group = next(p for p in self.manager.catalog()["projects"] if p["local"])
        ticket = self.prepare("project",group["key"])
        with patch("model_switch.rpc") as rpc:
            outcome = self.manager.perform("rename",dict(ticket=ticket, name="目录别名",confirm=True))
            self.assertTrue(outcome["ok"])
            rpc.assert_not_called()
        restored = Names(self.home, self.state)
        self.assertIn("目录别名",[t["project"] for t in restored.catalog()["threads"]])
        self.assertNotIn("C:", restored.path.read_text(encoding="utf-8"))

    def test_role_labels_and_junction_mapping(self):
        self.db.execute("UPDATE threads SET agent_role='test_verifier' WHERE id=?", (TASK,))
        self.db.execute("UPDATE threads SET name='主对话示例' WHERE id=?", (SID,))
        self.db.execute("INSERT INTO project_roots VALUES('p1','D:/Linked')")
        self.db.commit()
        with patch("projects._physical", return_value="C:\\Local\\Example"):
            labels=projects.describe(self.home, [FOLDER,TASK])
        self.assertIn("主对话示例 · 测试验证",labels[TASK]["name"])
        self.assertEqual(labels[FOLDER]["project"],"代码示例")

    def test_browser_origin_required_for_launch_and_rename(self):
        with app.create_server(self.home, port=0, state=self.state) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            thread.start()
            try:
                with patch.object(server.board.names,"perform") as act:
                    for path in ("/api/open-thread","/api/prepare-name","/api/suggest-name","/api/preview-names","/api/rename",
                                 "/api/prepare-archive","/api/archive"):
                        conn=http.client.HTTPConnection(*server.server_address, timeout=3)
                        try:
                            conn.request("POST",path,body="{}",headers={"X-Codex-Dashboard":"1",
                                         "Origin":"https://other.invalid","Content-Type":"application/json"})
                            self.assertEqual(conn.getresponse().status,403)
                        finally:
                            conn.close()
                    act.assert_not_called()
            finally:
                server.shutdown()
                thread.join(2)
