from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import insights
from usage import Monitor
from service import Board
from test_usage import DAY, ZERO, event, usage


class MetricsTests(unittest.TestCase):
    def test_restart_respects_last_successful_check(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            board=Board(root,root/"test.json")
            board.alerts.observe(dict(used=42,at=850,minutes=10080,reset=999999),900)
            board.last_check.write_text("800",encoding="ascii")
            clock=[1000.0]
            def advance(seconds):
                clock[0]+=seconds
            with patch("service.time.time",return_value=1000), \
                 patch("service.time.monotonic",side_effect=lambda:clock[0]), \
                 patch("service.time.sleep",side_effect=advance), \
                 patch.object(board,"snapshot"), \
                 patch.object(board,"poll_account",side_effect=StopIteration):
                with self.assertRaises(StopIteration):
                    board.run(use_account=True)
            self.assertEqual(clock[0],1400)

    def test_poll_every_ten_minutes_without_open_browser(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            board=Board(root,root/"test.json")
            clock=[100.0]
            polls=[]
            def delay(seconds):
                if clock[0]>=1300:
                    raise StopIteration
                clock[0]+=seconds
            def work(*args, **kwargs):
                clock[0]+=1
            with patch("service.time.monotonic",side_effect=lambda:clock[0]), \
                 patch("service.time.sleep",side_effect=delay), \
                 patch.object(board,"snapshot",side_effect=work), \
                 patch.object(board,"poll_account",side_effect=lambda:polls.append(clock[0])):
                with self.assertRaises(StopIteration):
                    board.run(use_account=True)
            self.assertEqual(polls,[100,700,1300])

    @patch("model_switch.rpc")
    def test_account_poll_only_reads_limits(self, rpc):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            board=Board(root, root/"test.json")
            def fake_call(method, params):
                self.assertEqual((method, params), ("account/rateLimits/read", {}))
                return {"rateLimitsByLimitId":{"codex":{"primary":{
                    "usedPercent":19, "windowDurationMins":10080, "resetsAt":4102444800}}}}
            rpc.side_effect=lambda work: work(fake_call)
            board.poll_account()
            self.assertEqual(board.account_status, "official")
            self.assertEqual(board.alerts.sample["used"], 19)
            rpc.side_effect=lambda work: {}
            board.poll_account()
            self.assertEqual(board.account_status, "failed")
            self.assertEqual(board.alerts.sample["used"],19)

    def test_live_quota_not_token_count(self):
        now = ZERO+12000
        samples = [insights.primary_sample({"primary": dict(used_percent=n, window_minutes=10080,
                                                            resets_at=now+400000)}, now+i)
                   for n,i in [(5,-3600), (6,-1800), (8,0)]]
        sample = insights.estimate(samples, now)
        self.assertEqual((sample["left"], sample["rate"]), (92, 3))
        self.assertAlmostEqual(sample["exhaustion"], now+92*1200)
        self.assertIsNone(insights.estimate(samples[1:], now+4000)["rate"])
        self.assertIsNone(insights.estimate(samples[:1], now)["rate"])
        self.assertIsNone(insights.estimate([samples[0], samples[2], samples[2]], now)["rate"])
        samples[0]["reset"] -= 300
        self.assertIsNone(insights.estimate(samples, now)["rate"])
        self.assertIsNone(insights.primary_sample(dict(primary=None), now))

    def test_rank_and_consumption_across_midnight(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/"sessions").mkdir()
            p=root/"sessions"/"rollout-2025-04-02-day.jsonl"
            p.write_bytes(event(-7200,"task_started")+usage(-4000,1)+usage(-2000,2)+
                          usage(-100,3)+usage(1,4)+event(5,"task_complete"))
            stats=Monitor(root).snapshot(DAY,ZERO+10)["stats"]
            self.assertEqual((stats["quarter"],stats["hour"]), (240,360))
            self.assertEqual([d["total"] for d in stats["daily"]], [120,360,0,0,0,0,0])

    @patch("model_switch.change", return_value={"ok":True})
    def test_ticket_is_single_use(self, change):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            board=Board(root, root/"test.json", allow_switch=True)
            board.tickets["once"]=(10**11,"test-id","gpt-6.3-astra","max")
            body=dict(ticket="once",model="gpt-6-luna")
            with self.assertRaises(ValueError):
                board.change(body)
            body["confirm"]=True
            self.assertTrue(board.change(body)["ok"])
            self.assertFalse(board.change(body)["ok"])
            change.assert_called_once_with("test-id","gpt-6.3-astra","gpt-6-luna")

    def test_recommended_settings_are_bound_to_the_original_ticket(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            board=Board(root,root/"test.json", allow_switch=True)
            old="gpt-6.3-astra"
            ticket=(10**11,"test-id",old,"max")
            board.tickets.update(one=ticket,second=ticket)
            body=dict(ticket="one",model=old,effort="high",confirm=True)
            def change(*args,**kwargs):
                self.assertEqual(args,("test-id",old,old))
                self.assertEqual(kwargs,dict(expected_effort="max",effort="high"))
                self.assertFalse(board.change(dict(body,ticket="second"))["ok"])
                return {"ok":True,"model":old,"effort":"high"}
            with patch("model_switch.change",side_effect=change) as mock:
                for invalid in [None,"invalid",[],True]:
                    with self.assertRaises(ValueError):
                        board.change(dict(body,effort=invalid))
                self.assertTrue(board.change(body)["ok"])
                self.assertFalse(board.change(body)["ok"])
                board.tickets["one"]=(1,"test-id",old,"max")
                self.assertFalse(board.change(body)["ok"])
                mock.assert_called_once()
