"""Forecast tests use only synthetic account-limit observations."""
from datetime import datetime
import json
import unittest
from unittest.mock import patch

import forecast
import insights

T = datetime(2026, 10, 5, 12).timestamp()
H, D = 3600, 86400


def sample(offset, used, reset=T+D, minutes=10080):
    return dict(at=T+offset, used=used, reset=reset, minutes=minutes)


def quota(h=20):
    return insights.estimate([sample(i*H, 38+4*i, T+h*H) for i in (-2, -1, 0)], T)


def stats(n=12):
    return dict(days=4, habitRate=2, errors=[dict(hours=h, n=n, mae=e) for h, e in [(1, 2), (3, 1)]])


class ForecastTests(unittest.TestCase):
    def test_habit_includes_idle_time_and_deduplicates(self):
        samples = [sample(i*H, u) for i, u in [(-48, 1), (-36, 13), (-24, 13), (-12, 19), (0, 19)]]
        result = forecast.history([*samples[::-1], *samples, sample(H, 90)], T)
        self.assertEqual((result["days"], result["habitRate"]), (2, 18/48))
        self.assertIsNone(forecast.history(samples[-2:], T)["habitRate"])

    def test_does_not_bridge_gaps_rollbacks_or_resets(self):
        samples = [sample(-7*D-60, 1), sample(-5*D, 4), sample(-3*D, 30),
                   sample(-2*D, 42), sample(-36*H, 62, T+2*D), sample(-24*H, 21),
                   sample(-12*H, 20), sample(0, 26)]
        result = forecast.history(samples, T)
        self.assertEqual(result["days"], 2)
        self.assertEqual(result["habitRate"], (12+6)/(24+12))

    def test_backtest_has_no_lookahead_and_uses_observation_time(self):
        samples = [sample(-4*H, 1), sample(-H, 10), sample(-H/2, 11), sample(0, 12),
                   sample(10, 16), sample(H, 18), sample(3*H-180, 24)]
        with patch("forecast.insights.estimate", wraps=insights.estimate) as predict:
            stats_ = forecast.history(samples+samples, T+3*H)
        for training, tick in [c.args for c in predict.call_args_list]:
            self.assertTrue(all(tick-3*H <= s["at"] <= tick for s in training))
        a, b = stats_["errors"]
        self.assertEqual(a, dict(hours=1, n=1, mae=4))
        self.assertEqual(b["n"], 1)
        self.assertAlmostEqual(b["mae"], 6.1)

    def test_unmatched_or_changed_windows_do_not_validate(self):
        start = [sample(-H, 10), sample(-H/2, 11), sample(0, 12)]
        for future in [sample(H, 14, T+2*D), sample(H, 14, minutes=300),
                       sample(H+601, 14), sample(H, 8)]:
            self.assertEqual(forecast.history(start+[future], T+2*H)["errors"][0]["n"], 0)
        late = start[:2]+[sample(-601, 12), sample(H, 16)]
        self.assertEqual(forecast.history(late, T+H)["errors"][0]["n"], 0)

    def test_scenarios_ranges_and_risk(self):
        view = forecast.describe(quota(), stats(), T)
        self.assertEqual(view["confidence"], "high")
        self.assertEqual(view["risk"], "high")
        self.assertEqual(view["current"], T+15.5*H)
        self.assertEqual(view["half"], T+31*H)
        self.assertEqual(view["habit"], T+31*H)
        self.assertAlmostEqual(view["budget"], 62/20)
        self.assertEqual(view["ranges"], [dict(hours=1, left=58, low=56, high=60),
                                          dict(hours=3, left=50, low=49, high=51)])
        view = forecast.describe(quota(14), stats(5), T)
        self.assertEqual((view["risk"], view["confidence"]), ("medium", "medium"))
        self.assertEqual(forecast.describe(quota(8), None, T)["risk"], "low")

    def test_sparse_error_history_omits_bounds_and_no_projection_past_reset(self):
        view = forecast.describe(quota(3), stats(4), T+600)
        self.assertEqual(view["confidence"], "low")
        self.assertEqual(len(view["ranges"]), 1)
        self.assertAlmostEqual(view["ranges"][0]["left"], 62-4*(1+1/6))
        self.assertIsNone(view["ranges"][0]["low"])
        self.assertIsNone(view["ranges"][0]["high"])
        self.assertEqual(forecast.describe(quota(1), stats(), T)["ranges"], [])

    def test_lagged_sample_budget_and_risk_use_same_origin(self):
        q = dict(at=9400, reset=13600, left=18, used=82, rate=16, period=3600, minutes=300)
        result = forecast.describe(q, stats(), 10000)
        self.assertAlmostEqual(result["budget"], 18*3600/4200)
        self.assertEqual(result["risk"], "high")
        self.assertGreater(q["rate"], result["budget"])

    def test_stale_expired_malformed_and_empty(self):
        q = quota()
        for case in [None, {}, dict(q, at=T-1201), dict(q, stale=True),
                     dict(q, reset=T), dict(q, left=float("inf")), dict(q, at=T+60)]:
            view = forecast.describe(case, stats(), T)
            self.assertEqual(view, dict(budget=None, confidence="none", risk="unknown",
                                        current=None, half=None, habit=None, ranges=[]))
        empty = forecast.describe(insights.estimate([sample(0, 100)], T), stats(), T)
        self.assertEqual((empty["risk"], empty["budget"]), ("empty", 0))
        single = forecast.describe(insights.estimate([sample(0, 30)], T), None, T)
        self.assertEqual(single["risk"], "unknown")
        self.assertIsNone(single["current"])
        bad = forecast.history([None, {}, sample(-60, float("nan")), sample(0, 0)], T)
        json.dumps([bad, forecast.describe(dict(q, rate=float("inf")), bad, T)], allow_nan=False)

    def test_dense_data_remains_hourly(self):
        samples = [sample((i-10080)*60, 5+(i % 1440)/20, T+(i//1440-6)*D) for i in range(10080)]
        result = forecast.history(samples, T)
        self.assertEqual(result["days"], 7)
        self.assertAlmostEqual(result["habitRate"], 3)
        for e in result["errors"]:
            self.assertTrue(80 < e["n"] <= 168)
            self.assertAlmostEqual(e["mae"], 0)
