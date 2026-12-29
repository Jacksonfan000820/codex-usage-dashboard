"""Synthetic histories only. No actual Codex home or fixed port is used."""
import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import app
from usage import Monitor, STALE

DAY = date(2025, 4, 7)
ZERO = datetime.combine(DAY, datetime.min.time()).timestamp()


def event(sec, kind, **data):
    stamp = datetime.fromtimestamp(ZERO + sec, timezone.utc).isoformat()
    if kind not in ("session_meta", "turn_context"):
        data, kind = {"type": kind, **data}, "event_msg"
    return (json.dumps(dict(timestamp=stamp, type=kind, payload=data)) + "\n").encode()


def usage(sec, n, last=1):
    def tokens(k):
        return dict(input_tokens=100*k, cached_input_tokens=80*k,
                    output_tokens=20*k, reasoning_output_tokens=5*k, total_tokens=120*k)
    return event(sec, "token_count", info=dict(total_token_usage=tokens(n),
                                               last_token_usage=tokens(last)))


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "sessions" / "rollout-2025-04-06-demo.jsonl"
        self.log.parent.mkdir()
        self.monitor = Monitor(self.root)

    def turn(self, now=30, day=DAY):
        snap = self.monitor.snapshot(day, ZERO + now)
        self.assertEqual(snap["skipped"], 0)
        return snap["sessions"][0]["turns"][0]

    def append(self, data):
        with self.log.open("ab") as f:
            f.write(data)

    def test_cross_midnight_and_repeated_counts(self):
        self.append(event(-15, "task_started") + usage(-3, 51) + usage(0, 51)
                    + usage(3, 52) + usage(4, 52) + usage(8, 53)
                    + event(12, "task_complete", duration_ms=25000))
        before = self.turn(day=DAY - timedelta(days=1))
        self.assertEqual((before["status"], before["seconds"]), ("continued", 15))
        self.assertEqual(before["parts"][0]["input"], 100)
        row = self.turn()
        self.assertEqual((row["status"], row["seconds"]), ("done", 10))
        part = row["parts"][0]
        self.assertEqual([part[k] for k in ("input", "cached", "output", "reasoning", "responses")],
                         [200, 160, 40, 10, 2])
        self.assertEqual(self.turn(), row)

    def test_partial_append_then_truncate(self):
        line = usage(12, 2)
        self.append(event(2, "task_started") + usage(4, 1) + line[:-10])
        self.assertEqual(self.turn()["parts"][0]["responses"], 1)
        self.append(line[-10:])
        self.assertEqual(self.turn()["parts"][0]["responses"], 2)
        self.log.write_bytes(event(14, "task_started") + usage(15, 7))
        self.assertEqual(self.turn()["parts"][0]["input"], 100)

    def test_payload_key_order_does_not_drop_usage(self):
        message = json.loads(usage(2, 1))
        payload = message["payload"]
        payload["type"] = payload.pop("type")
        self.append(event(1, "task_started") + json.dumps(message).encode() + b"\n")
        self.assertEqual(self.turn()["parts"][0]["input"], 100)

    def test_running_stale_aborted(self):
        self.append(event(1, "task_started", turn_id="a") + usage(2, 1))
        self.assertEqual(self.turn()["status"], "running")
        self.assertEqual(self.turn(2 + STALE)["status"], "idle")
        self.append(usage(3 + STALE, 2) + event(4 + STALE, "turn_aborted", turn_id="a"))
        row = self.turn(5 + STALE)
        self.assertEqual((row["status"], row["seconds"]), ("aborted", 3 + STALE))

    def test_fork_replay_model_change_and_archived_duplicate(self):
        self.append(event(6, "session_meta", id="worker", source={"subagent": {}},
                          forked_from_id="parent")
                    + event(6, "task_started", started_at=ZERO - 20) + usage(6, 30)
                    + event(7, "task_started") + event(8, "turn_context", model="one")
                    + usage(9, 31) + event(10, "thread_settings_applied",
                                           thread_settings={"model": "two", "service_tier": "priority"})
                    + usage(11, 32))
        archive = self.root / "archived_sessions"
        archive.mkdir()
        (archive / self.log.name).write_bytes(self.log.read_bytes())
        session, = self.monitor.snapshot(DAY, ZERO + 30)["sessions"]
        self.assertTrue(session["agent"])
        turn, = session["turns"]
        first, second = turn["parts"]
        self.assertEqual((first["model"], second["model"], second["tier"]), ("one", "two", "fast"))
        self.assertEqual(first["input"] + second["input"], 200)

    def test_today_settings_are_separate_from_historical_usage(self):
        self.append(event(1, "task_started") + event(2, "turn_context", model="one", effort="high")
                    + usage(3, 1) + event(4, "task_complete") +
                    event(86401, "thread_settings_applied", thread_settings={"model":"two", "effort":"medium"}))
        session, = self.monitor.snapshot(DAY, ZERO+86500)["sessions"]
        self.assertEqual((session["currentModel"], session["currentEffort"]), ("two", "medium"))
        self.assertEqual(session["turns"][0]["parts"][0]["effort"], "high")

    def test_repeated_launch_cannot_take_over_the_same_port(self):
        with app.create_server(self.root, port=0) as first:
            with self.assertRaises(OSError):
                with app.create_server(self.root, port=first.server_port):
                    self.fail("two servers bound the same port")

    def test_read_only_default_issues_no_ticket_and_denies_writes(self):
        self.append(event(1, "session_meta", id="11111111-1111-7111-8111-111111111111")
                    + event(2, "task_started")
                    + event(3, "turn_context", model="gpt-6.3-astra", effort="high")
                    + usage(4, 1) + event(5, "task_complete"))
        with app.create_server(self.root, port=0, state=self.root / "test.json") as server:
            board = server.board
            snapshot = board.snapshot(DAY)
            self.assertFalse(snapshot["switchEnabled"])
            self.assertFalse(snapshot["sessions"][0]["canSwitch"])
            self.assertNotIn("ticket", snapshot["sessions"][0])
            self.assertFalse(board.tickets)
            params = dict(ticket="demo", model="gpt-6-luna", confirm=True)
            board.tickets["demo"] = (10**11, "test-id", "gpt-6.3-astra", "max")
            with patch("model_switch.change") as change:
                with self.assertRaises(PermissionError):
                    board.change(params)
                thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
                thread.start()
                conn = http.client.HTTPConnection(*server.server_address, timeout=3)
                try:
                    conn.request("POST", "/api/model", body=json.dumps(params), headers={
                        "Origin": f"http://127.0.0.1:{server.server_port}",
                        "Content-Type": "application/json", "X-Codex-Dashboard": "1"})
                    self.assertEqual(conn.getresponse().status, 403)
                finally:
                    conn.close()
                    server.shutdown()
                    thread.join(2)
                change.assert_not_called()
        with app.create_server(self.root, port=0, state=self.root / "test.json", allow_switch=True) as server:
            snapshot = server.board.snapshot(DAY)
            self.assertTrue(snapshot["switchEnabled"])
            self.assertTrue(snapshot["sessions"][0]["canSwitch"])
            self.assertIn(snapshot["sessions"][0]["ticket"], server.board.tickets)

    def test_api_is_local_and_does_not_return_messages_or_paths(self):
        self.append(event(1, "session_meta", id="demo", cwd="private-dir")
                    + event(1, "task_started") + event(2, "user_message", message="private-text")
                    + usage(3, 1) + event(4, "task_complete", last_agent_message="private-answer"))
        server = app.create_server(self.root, port=0, state=self.root / "synthetic.json", allow_switch=True)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertTrue(app.running(server.server_port))

        def request(path="/api/usage?day=2025-04-07", **headers):
            conn = http.client.HTTPConnection(*server.server_address, timeout=3)
            try:
                conn.request("GET", path, headers=headers)
                res = conn.getresponse()
                self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
                return res.status, res.read()
            finally:
                conn.close()

        tag = {"X-Codex-Dashboard": "1"}
        status, data = request(**tag)
        self.assertEqual(status, 200)
        self.assertNotIn(b"private-", data)
        self.assertEqual(json.loads(data)["sessions"][0]["turns"][0]["parts"][0]["output"], 20)
        self.assertEqual(request()[0], 403)
        with patch("projects.main_index", return_value=[{"name": "测试"}]) as index:
            self.assertEqual(request("/api/session-index")[0], 403)
            self.assertEqual(request("/api/session-index", **tag, **{"Sec-Fetch-Site":"cross-site"})[0], 403)
            index.assert_not_called()
            status, entries = request("/api/session-index", **tag)
            self.assertEqual((status, json.loads(entries)), (200, [{"name": "测试"}]))
            index.assert_called_once_with(server.board.monitor.home)
            index.return_value = None
            self.assertEqual(request("/api/session-index", **tag)[0], 503)
            self.assertEqual(request("/api/session-index?path=other", **tag)[0], 400)
        for key, value in [("Host", "other.invalid"), ("Origin", "https://other.invalid"),
                           ("Sec-Fetch-Site", "cross-site")]:
            self.assertEqual(request(**tag, **{key: value})[0], 403)
        self.assertEqual(request("/api/usage?day=bad", **tag)[0], 400)
        self.assertEqual(request("/../usage.py", **tag)[0], 404)

        def write(path, body, origin):
            conn = http.client.HTTPConnection(*server.server_address, timeout=3)
            try:
                conn.request("POST", path, body=json.dumps(body),
                             headers={**tag, "Content-Type":"application/json", "Origin":origin})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()
        local = f"http://127.0.0.1:{server.server_port}"
        self.assertEqual(write("/api/alerts", {"notify":False}, "https://other.invalid")[0], 403)
        self.assertEqual(write("/api/alerts", {"notify":"yes"}, local)[0], 400)
        self.assertFalse(json.loads(write("/api/alerts", {"notify":False}, local)[1])["settings"]["notify"])
        with patch("model_switch.change", return_value={"ok":True}) as switch:
            server.board.tickets["demo"] = (10**11, "test-id", "gpt-6.3-astra", "max")
            params = dict(ticket="demo", model="gpt-6-luna", confirm=True)
            self.assertEqual(write("/api/model", params, "https://other.invalid")[0], 403)
            self.assertTrue(json.loads(write("/api/model", params, local)[1])["ok"])
            self.assertFalse(json.loads(write("/api/model", params, local)[1])["ok"])
            switch.assert_called_once_with("test-id", "gpt-6.3-astra", "gpt-6-luna")
