"""Mocked stdio only. No Codex executable, account, or thread is accessed."""
import io
import json
import os
import subprocess
import threading
import unittest
from unittest.mock import MagicMock, patch

import model_switch as switch

TID = "11111111-1111-7111-8111-111111111111"
OLD, NEW = switch.MODELS[:2]


def thread(model, **fields):
    return {"thread": {"id": TID, "model": model, **fields}}


class ModelSwitchTests(unittest.TestCase):
    def setUp(self):
        self.which = patch("model_switch.shutil.which", return_value="mock/codex.exe").start()
        self.launch = patch("model_switch.subprocess.Popen").start()
        self.addCleanup(patch.stopall)
        self.proc = self.launch.return_value
        self.proc.poll.return_value = 0

    def replies(self, *items):
        stream = [dict(method="notification", params={"ignore": "x" * 150000})]
        stream.extend({"id": i, **(item if "error" in item else {"result": item})}
                      for i, item in enumerate(items, 1))
        self.proc.stdout = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in stream))

    def sent(self):
        return [json.loads(c.args[0]) for c in self.proc.stdin.write.call_args_list]

    def test_success_verifies_readback_and_exact_method_parameters(self):
        self.replies({}, thread(OLD), thread(OLD), {}, thread(NEW))
        self.assertEqual(switch.change(TID, OLD, NEW), {"ok": True, "model": NEW})
        self.which.assert_called_once_with("codex.exe" if os.name == "nt" else "codex")
        self.assertEqual(self.launch.call_args.args[0], ["mock/codex.exe", "app-server", "--listen", "stdio://"])
        self.assertFalse(self.launch.call_args.kwargs["shell"])
        self.assertEqual(self.launch.call_args.kwargs["stderr"], subprocess.DEVNULL)
        sent = self.sent()
        self.assertTrue(sent[0]["params"]["capabilities"]["experimentalApi"])
        self.assertEqual([s["method"] for s in sent], ["initialize", "initialized", "thread/read",
                         "thread/resume", "thread/settings/update", "thread/read"])
        self.assertNotIn("id", sent[1])
        self.assertEqual(sent[2]["params"], {"threadId": TID, "includeTurns": False})
        self.assertEqual(sent[3]["params"], {"threadId": TID, "excludeTurns": True})
        self.assertEqual(sent[4]["params"], {"threadId": TID, "model": NEW})
        self.assertEqual(sent[5]["params"], sent[2]["params"])
        self.assertTrue(self.proc.stdout.closed)

    def test_combined_change_and_effort_only_are_verified(self):
        for target in (NEW, OLD):
            with self.subTest(target=target):
                self.proc.stdin.reset_mock()
                start = thread(OLD, reasoningEffort="max", attachedToThreadId="user-linked")
                self.replies({}, start, start, {}, thread(target, reasoningEffort="high"))
                result = switch.change(TID, OLD, target, expected_effort="max", effort="high")
                self.assertEqual(result, {"ok": True, "model": target, "effort": "high"})
                calls = self.sent()
                self.assertEqual(calls[4]["method"], "thread/settings/update")
                self.assertEqual(calls[4]["params"], {"threadId": TID, "model": target, "effort": "high"})
                self.assertEqual(calls[5]["method"], "thread/read")

    def test_invalid_effort_fails_before_launch(self):
        for expected, effort in [(None, "high"), ("high", None), ([], "low"), ("max", []),
                                 ("unknown", "high"), ("low", "unknown"), ("high", "persistent"),
                                 ("max", "ultra")]:
            result = switch.change(TID, OLD, "gpt-6-luna", expected_effort=expected, effort=effort)
            self.assertFalse(result["ok"])
        self.which.assert_not_called()

    def test_reject_unsafe_or_changed_thread_before_update(self):
        before = thread(OLD, reasoningEffort="max")
        for fields in [{"reasoningEffort":"low"}, {"reasoningEffort":None}, {"id":"other"},
                       {"id":None}, {"status":{"type":"active"}}, {"parentThreadId":"parent"},
                       {"source":{"subAgent":"review"}}, {"agentRole":"worker"},
                       {"path":r"C:\example\ARCHIVED_SESSIONS\demo.jsonl"},
                       {"path":"/home/example/archived_sessions/demo.jsonl"}]:
            wrong = thread(OLD, **({"reasoningEffort":"max"} | fields))
            for sequence in ((wrong,), (before, wrong)):
                self.proc.stdin.reset_mock()
                self.replies({}, *sequence)
                result = switch.change(TID, OLD, NEW, expected_effort="max", effort="high")
                self.assertFalse(result["ok"])
                self.assertEqual(self.sent()[-1]["method"], "thread/read" if len(sequence)==1 else "thread/resume")

    def test_effort_readback_and_noop(self):
        before = thread(OLD, reasoningEffort="high")
        self.replies({}, before, before, {}, thread(NEW, reasoningEffort="high"))
        result = switch.change(TID, OLD, NEW, expected_effort="high", effort="medium")
        self.assertFalse(result["ok"])
        self.assertIn("未确认", result["error"])
        self.proc.stdin.reset_mock()
        self.replies({}, before)
        result = switch.change(TID, OLD, OLD, expected_effort="high", effort="high")
        self.assertEqual(result, {"ok":True, "model":OLD, "effort":"high"})
        self.assertEqual(self.sent()[-1]["method"], "thread/read")

    def test_invalid_targets_fail_before_startup(self):
        for args in [(TID+"x", OLD, NEW), (None, OLD, NEW), (TID, OLD, "gpt-6.9-example"),
                     (TID, "model\n", NEW), (TID, OLD, None), (TID, ["gpt"], NEW)]:
            self.assertFalse(switch.change(*args)["ok"])
        self.which.assert_not_called()
        self.launch.assert_not_called()

    def test_concurrent_change_blocks_write(self):
        for replies in [({}, thread(NEW)), ({}, thread(OLD), thread(NEW))]:
            self.replies(*replies)
            self.assertFalse(switch.change(TID, OLD, NEW)["ok"])
        self.assertNotIn("thread/settings/update", [s["method"] for s in self.sent()])

    def test_occupied_thread_not_retried_and_no_raw_error(self):
        self.replies({}, thread(OLD), {"error": {"message": "private already has an active writer"}})
        result = switch.change(TID, OLD, NEW)
        self.assertFalse(result["ok"])
        self.assertIn("占用", result["error"])
        self.assertNotIn("private", result["error"])
        self.assertEqual(len(self.sent()), 4)

    def test_unverified_result_not_claimed_as_success(self):
        self.replies({}, thread(OLD), thread(OLD), {}, thread(OLD))
        self.assertFalse(switch.change(TID, OLD, NEW)["ok"])

    def test_corrupt_data_and_launch_error_are_sanitized(self):
        self.proc.stdout = io.BytesIO(b"private\n")
        result = switch.change(TID, OLD, NEW)
        self.assertFalse(result["ok"])
        self.assertNotIn("private", result["error"])
        self.launch.side_effect = FileNotFoundError("private")
        self.assertNotIn("private", switch.change(TID, OLD, NEW)["error"])

    def test_timeout_stops_subprocess_and_closes_pipe(self):
        stop = threading.Event()
        self.proc.stdout = MagicMock()
        self.proc.stdout.__iter__.side_effect = lambda: (stop.wait(3), iter(()))[1]
        self.proc.poll.return_value = None
        self.proc.kill.side_effect = stop.set
        with self.assertRaisesRegex(switch.RpcError, "超时"):
            switch.rpc(lambda call: self.fail("handshake should block"), timeout=.04)
        self.proc.kill.assert_called_once()
        self.proc.stdout.close.assert_called_once()
