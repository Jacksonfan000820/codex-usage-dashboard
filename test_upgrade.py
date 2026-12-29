import os
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import reminders
from service import Board
from test_usage import DAY, ZERO, event, usage
from usage import Monitor, SKIP


class Upgrades(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "sessions").mkdir()
        self.path = self.root / "sessions" / "rollout-2025-04-06-check.jsonl"
        self.state = self.root / "state.json"

    def test_real_log_ordinal_and_unfamiliar_layout(self):
        self.assertTrue(SKIP.match(b'{"timestamp":"T","ordinal":4,"type":"response_item","payload":{}}'))
        self.assertTrue(SKIP.match(b'{"timestamp":"T","ordinal":5,"type":"event_msg","payload":{"type":"item_completed"}}'))
        self.assertFalse(SKIP.match(b'{"timestamp":"T","ordinal":6,"type":"event_msg","payload":{"type":"token_count"}}'))
        self.assertFalse(SKIP.match(b'{"payload":{"type":"response_item"},"type":"event_msg"}'))

    def test_mtime_before_first_day_in_week(self):
        self.path.write_bytes(event(-60, "task_started") + usage(100, 1) + event(120, "task_complete"))
        os.utime(self.path, (ZERO-100, ZERO-100))
        for lag in [0, 5, 6]:
            snap = Monitor(self.root).snapshot(DAY+timedelta(days=lag), ZERO+86400*7)
            self.assertEqual(snap["stats"]["daily"][lag]["total"], 120)

    def test_two_adjacent_windows_and_day_boundary(self):
        self.path.write_bytes(event(-42, "task_started") + usage(-3, 1) + usage(1, 2) +
                              usage(900, 3) + usage(1700, 4) + event(1710, "task_complete"))
        result = Monitor(self.root).snapshot(DAY, ZERO+1800)
        part = result["sessions"][0]["turns"][0]["parts"][0]
        self.assertEqual((part["recent"], part["prior"]), (240, 120))
        self.assertEqual(result["stats"]["quarter"], 240)

    @patch("reminders.alert")
    def test_previous_window_never_overwrites_display_or_rearms_on_restart(self, notify):
        board = Board(self.root, self.state)
        old, new = ZERO+500000, ZERO+590000
        for i, (used, reset, expected) in enumerate([(35, old, 65), (0, new, 100),
                                                    (35, old+5, 100), (0, new+60, 100),
                                                    (3, new-180, 97)]):
            at = ZERO + 100 + i*600
            if i == 2:
                board = Board(self.root, self.state)
            board.official.append(dict(used=used, at=at, minutes=10080, reset=reset))
            with patch("service.time.time", return_value=at):
                result = board.snapshot(date.today())
            self.assertEqual(result["quota"]["left"], expected)
            self.assertEqual(100-board.alerts.sample["used"], expected)
            self.assertEqual(len(result["alerts"]["history"]), min(1, i))
        notify.assert_called_once()

    def test_history_span_uses_calendar_days_including_ties(self):
        self.path.write_bytes(event(-91*86400, "task_started") +
                              b"".join(usage(-lag*86400+1, n) for n, lag in enumerate(
                                  [90, 89, 29, 6, 6, 0], 1)) + event(3, "task_complete"))
        for span, days in ((7, 2), (30, 3), (90, 4), (0, 5)):
            data = Monitor(self.root).snapshot(DAY, ZERO+100, span=span)
            stats = data["stats"]
            self.assertEqual(stats["rank"]["days"], days)
            self.assertEqual(stats["rank"]["position"], 2)
            self.assertEqual(stats["rank"]["lower"], 0)
            self.assertEqual(stats["daily"][0]["total"], 120)

    def test_no_rank_on_zero_day(self):
        self.path.write_bytes(event(-60, "task_started") + usage(-55, 1) + event(-50, "task_complete"))
        stats = Monitor(self.root).snapshot(DAY, ZERO+100)["stats"]
        self.assertIsNone(stats["rank"]["position"])
        self.assertIsNone(stats["rank"]["percentile"])

    def test_weekly_deadline_drift_does_not_hide_a_reset(self):
        store = reminders.Reminders(self.state)
        def observe(sec, used, shift):
            row = dict(used=used, at=ZERO+sec, reset=ZERO+500000+shift, minutes=10080)
            return store.observe(row, row["at"])
        self.assertIsNone(observe(0, 5, 540))
        self.assertIsNone(observe(36000, 22, 0))
        self.assertEqual(store.sample["used"], 22)
        self.assertEqual(observe(68000, 2, 88380)["kind"], "early")
        self.assertIsNone(observe(68100, 22, 540))
        self.assertEqual(store.sample["used"], 2)
        self.assertEqual(len(store.history), 1)

    @patch("reminders.alert")
    def test_reset_and_late_report_in_same_refresh(self, notify):
        b = Board(self.root, self.state)
        old = dict(at=ZERO+1000, used=90, reset=ZERO+15000, minutes=10080)
        fresh = dict(at=ZERO+1500, used=5, reset=ZERO+16000, minutes=10080)
        b.alerts.observe(old, ZERO+1000)
        b.official = [dict(old, at=ZERO+1510), fresh, old]
        with patch("service.time.time", return_value=ZERO+1510):
            for _ in range(2):
                snap = b.snapshot(date.today())
                self.assertEqual(snap["quota"]["left"], 95)
                self.assertEqual(b.alerts.sample, fresh)
                self.assertEqual(len(b.alerts.history), 1)
        notify.assert_called_once()

    def test_change_of_window_recomputes_history(self):
        b = Board(self.root, self.state)
        with patch("forecast.history", return_value={"days":0}) as history:
            for i, minutes in enumerate([10080, 10080, 300]):
                b.official.append(dict(at=ZERO+i, used=10, reset=ZERO+8000, minutes=minutes))
                with patch("service.time.time", return_value=ZERO+i):
                    b.snapshot(date.today())
        self.assertEqual(history.call_count, 2)

    def test_progressive_loading_does_not_block_reminders_or_publish_partial_rank(self):
        self.path.write_bytes(event(-60, "task_started") + usage(100, 1) + event(120, "task_complete"))
        old = self.path.with_name("rollout-2025-04-01-old.jsonl")
        old.write_bytes(event(-3*86400, "task_started") + usage(-3*86400+3, 1) +
                        event(-3*86400+5, "task_complete"))
        os.utime(old, (ZERO-3*86400, ZERO-3*86400))
        board = Board(self.root, self.state)
        ready, finish = threading.Event(), threading.Event()
        from usage import Rollout
        real = Rollout.read
        def hold(log, stat):
            if log.path == old:
                ready.set()
                finish.wait(4)
            return real(log, stat)
        with patch("service.time.time", return_value=ZERO+1000), patch.object(Rollout, "read", hold):
            initial = board.snapshot(DAY, progressive=True)
            worker = board.loader
            try:
                self.assertTrue(ready.wait(2))
                self.assertEqual(len(initial["sessions"]), 1)
                self.assertIsNone(initial["stats"]["rank"])
                self.assertEqual(initial["stats"]["pending"], 1)
                self.assertEqual(board.snapshot(DAY, preview=True), {"now":ZERO+1000})
                self.assertFalse(finish.is_set())
            finally:
                finish.set()
                if worker:
                    worker.join(5)
            final = board.snapshot(DAY, progressive=True)
        self.assertEqual(final["sessions"], initial["sessions"])
        self.assertEqual(final["stats"]["rank"]["days"], 2)
        self.assertEqual(final["stats"]["rank"]["position"], 1)
        self.assertEqual(final["stats"]["rank"]["percentile"], 0)
        self.assertEqual(final["stats"]["pending"], 0)
