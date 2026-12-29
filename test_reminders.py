import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import reminders


def sample(at=1000, reset=2000, used=90, minutes=300):
    return dict(at=at, reset=reset, used=used, minutes=minutes)


class ReminderTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.json"
        self.store = reminders.Reminders(self.path)

    def test_cycle_needs_new_sample_after_expiry(self):
        self.assertIsNone(self.store.observe(sample(), 1000))
        self.assertIsNone(self.store.observe(None, 2030))
        self.assertIsNone(self.store.observe(sample(), 2030))
        new = sample(2050, 20050, 1)
        event = self.store.observe(new, 2051)
        self.assertEqual(event["kind"], "cycle")
        self.assertEqual(event["at"], 2050)
        reopened = reminders.Reminders(self.path)
        self.assertEqual(reopened.snapshot()["history"], [event])
        with patch.object(reopened, "_save") as save:
            self.assertIsNone(reopened.observe(new, 2100))
            self.assertIsNone(reopened.observe(sample(), 2100))
            reopened.update({"cycle": False})
            save.assert_not_called()

    def test_early_and_snapshot_isolation(self):
        self.store.observe(sample(), 1000)
        ev = self.store.observe(sample(1500, 19500, 4), 1500)
        self.assertEqual(ev["kind"], "early")
        ev["kind"] = "changed"
        self.store.snapshot()["history"][0]["text"] = "changed"
        self.assertEqual(self.store.snapshot()["history"][0]["kind"], "early")
        self.assertNotEqual(self.store.snapshot()["history"][0]["text"], "changed")

    def test_boundary_jitter_and_late_old_window(self):
        self.store.observe(sample(), 1000)
        self.assertIsNone(self.store.observe(sample(1999, 20000, 0), 2000))
        self.assertEqual(self.store.observe(sample(2002, 20000, 2), 2002)["kind"], "cycle")
        self.assertIsNone(self.store.observe(sample(2003, 2006, 99), 2003))
        self.assertIsNone(self.store.observe(sample(2007, 20000, 3), 2007))
        self.assertEqual(len(self.store.snapshot()["history"]), 1)

    def test_no_false_positives(self):
        for other in (sample(1500, 2004, 5), sample(1500, 19500, 87),
                      sample(1500, 19500, 5, 10080), sample(999, 19000, 1),
                      sample(2002, 2004, 2), sample(1500, 19000, float("nan")),
                      sample(1500, 1600, 110), {}, "bad", None):
            with self.subTest(other=other):
                self.path.unlink(missing_ok=True)
                s = reminders.Reminders(self.path)
                s.observe(sample(), 1000)
                self.assertIsNone(s.observe(other, 2020))
                self.assertEqual(s.snapshot()["history"], [])

    def test_partial_settings_and_seed(self):
        self.path.write_text(json.dumps({"history": [], "settings": {"sound": False},
                                         "sample": sample()}), encoding="utf-8")
        s = reminders.Reminders(self.path)
        expected = dict(notify=False, toast=True, cycle=False, flash=True, sound=False)
        self.assertEqual(s.update({"notify": False})["settings"], expected)
        for bad in ({"sound": 1}, {"notify": "false"}, {"other": True}, []):
            with self.assertRaises(ValueError):
                s.update(bad)
        s = reminders.Reminders(self.path)
        self.assertEqual(s.snapshot()["settings"], expected)
        self.assertEqual(s.observe(sample(1500, 19500, 4), 1500)["kind"], "early")

    def test_failed_write_leaves_baseline_intact(self):
        self.store.observe(sample(), 1000)
        before = self.path.read_bytes()
        with patch.object(reminders.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.store.observe(sample(1500, 19500, 4), 1500)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.snapshot()["history"], [])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_corrupt_file_and_bounded_history(self):
        self.path.write_text("not json", encoding="utf-8")
        s = reminders.Reminders(self.path)
        self.assertEqual(s.snapshot()["settings"], reminders.DEFAULTS)
        for i in range(102):
            at = 1000 + i * 18000
            s.observe(sample(at, at + 18000, 1), at)
        history = reminders.Reminders(self.path).snapshot()["history"]
        self.assertEqual(len(history), 100)
        self.assertEqual(history[0]["at"], at)
        self.assertEqual(history[-1]["at"], 37000)

    @patch("reminders._sound")
    @patch("reminders._toast")
    def test_alert_switches_no_notifications(self, toast, sound):
        with patch.object(reminders.os, "name", "nt"):
            reminders.alert({"kind": "cycle"}, reminders.DEFAULTS)
            reminders.alert({"kind": "early"}, dict(reminders.DEFAULTS, notify=False))
            toast.assert_not_called()
            sound.assert_not_called()
            reminders.alert({"kind": "early", "text": "untrusted"}, dict(reminders.DEFAULTS, sound=False))
            toast.assert_called_once_with(reminders.MESSAGES["early"])
            sound.assert_not_called()
            reminders.alert({"kind": "cycle"}, dict(reminders.DEFAULTS, cycle=True, toast=False))
            sound.assert_called_once()
            self.assertEqual(toast.call_count, 1)
