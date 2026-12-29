"""Same-clock baselines use synthetic, local-time samples only."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import insights
from test_usage import DAY, ZERO, event, usage
from usage import Monitor


def snapshot(points, now=3600, span=7):
    # One row = days before selection, seconds after midnight, input, cached, output.
    samples = [(ZERO-lag*86400+at, "sample", "standard", "", (given, cached, out, 0))
               for lag, at, given, cached, out in points]
    turn = SimpleNamespace(samples=samples, start=min(x[0] for x in samples),
                           last=max(x[0] for x in samples))
    return insights.analyze([SimpleNamespace(limits=[], turns=[turn])], DAY, ZERO+now, span)[0]


class HealthTests(unittest.TestCase):
    def test_compare_equal_elapsed_time_without_changing_full_day_ranks(self):
        points = [(lag, 3600, lag*100, lag*80, lag*10) for lag in range(8)]
        points.extend([(0, 5, 400, 370, 40), (0, 3601, 10000, 0, 0),
                       (8, 0, 90000, 0, 0), (2, 4000, 50000, 0, 0)])
        stats = snapshot(points)
        result = stats["health"]
        self.assertEqual(result["count"], 7)
        self.assertEqual(result["level"], "normal")
        self.assertEqual(result["median"]["total"], 440)
        self.assertEqual(result["current"]["uncached"], 30)
        self.assertEqual(result["change"], 0)
        self.assertEqual([s["total"] for s in result["series"]], [770,660,550,440,330,220,110,440])
        self.assertEqual([d["total"] for d in stats["daily"]][:3], [440,110,50220])
        self.assertEqual(stats["rank"]["days"], 7)
        for span in (0, 30, 90):
            self.assertEqual(snapshot(points, span=span)["health"], result)

    def test_previous_date_compares_complete_calendar_days(self):
        points = [(d, 86399, 100, 20, 10) for d in range(8)]
        points.extend([(-1, 0, 100000, 0, 0), (8, 86399, 20000, 0, 0)])
        result = snapshot(points, 86400+10)["health"]
        self.assertEqual(result["current"]["total"], 110)
        self.assertEqual(result["median"]["total"], 110)
        self.assertEqual(result["count"], 7)

    def test_grade_boundaries_and_insufficient_observations(self):
        history = [(d, 3, 100, 80, 0) for d in (1,2,4)]
        for total, grade in [(0,"empty"), (79,"light"), (80,"normal"),
                             (120,"normal"), (121,"heavy")]:
            with self.subTest(total=total):
                result = snapshot(history+[(0, 5, total, 0, 0)])["health"]
                self.assertEqual(result["level"], grade)
        thin = snapshot(history[:2]+[(4, 5000, 300, 0, 0), (0, 5, 100, 0, 0)])["health"]
        self.assertEqual((thin["count"], thin["level"]), (2, "insufficient"))
        self.assertIsNone(thin["change"])
        self.assertIsNone(thin["median"])
        self.assertIsNone(thin["series"][3]["total"])

    def test_cache_is_weighted_within_day_and_medians_are_per_metric(self):
        history = [(d, 300, d*100, 0, 50) for d in (1,2,3,4)]
        result = snapshot(history+[(0, 300, 1000, 900, 5),(0, 350, 10, 0, 4)])["health"]
        self.assertAlmostEqual(result["current"]["cacheRate"], 90000/1010)
        self.assertEqual(result["median"]["total"], 300)
        self.assertEqual(result["median"]["uncached"], 250)
        self.assertEqual(result["current"]["responses"], 2)
        self.assertEqual(result["current"]["output"], 9)
        self.assertEqual(result["current"]["total"], 1019)
        self.assertEqual(result["current"]["uncached"], 110)
        only_output = snapshot([(d, 0, 0, 0, 20) for d in range(4)])["health"]
        self.assertIsNone(only_output["median"]["cacheRate"])
        json.dumps(only_output, allow_nan=False)

    def test_eighth_date_mtime_lag_and_partial_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / "sessions"
            folder.mkdir()
            p = folder / "rollout-2025-03-30-old.jsonl"
            t = -7*86400
            p.write_bytes(event(t-60, "task_started")+usage(t+5, 1)+event(t+20, "task_complete"))
            os.utime(p, (ZERO+t-60, ZERO+t-60))
            monitor = Monitor(home)
            late = ZERO+20*86400
            first = monitor.snapshot(DAY, late, defer=True)["stats"]
            self.assertEqual(first["pending"], 1)
            self.assertIsNone(first["health"])
            final = monitor.snapshot(DAY, late)["stats"]
            self.assertEqual(final["health"]["series"][0]["total"], 120)
            self.assertEqual(final["rank"]["days"], 0)
            p.write_bytes(b"bad-json\n")
            damaged = monitor.snapshot(DAY, late)
            self.assertEqual(damaged["skipped"], 1)
            self.assertIsNone(damaged["stats"]["health"])
