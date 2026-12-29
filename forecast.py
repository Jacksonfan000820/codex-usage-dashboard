"""Quota-only scenarios and hourly walk-forward validation. No token conversion."""
from bisect import bisect_left, bisect_right
from datetime import datetime
from math import isfinite

import insights

HOUR, DAY = 3600, 86400
HORIZONS = (1, 3)
NEAR = 600
MIN_ERRORS = 5


def _number(x):
    return type(x) in (int, float) and abs(x) < 10**15 and isfinite(x)


def _sample(s):
    return (isinstance(s, dict) and all(_number(s.get(k)) for k in ("at", "used", "reset", "minutes"))
            and 0 < s["at"] < s["reset"] and 0 <= s["used"] <= 100 and s["minutes"] > 0)


def _same(a, b):
    return (a["minutes"] == b["minutes"] and abs(a["reset"] - b["reset"]) < 120
            and b["at"] < a["reset"] and b["used"] >= a["used"])


def history(samples, now, *, minutes=None):
    """Seven rolling days. Count observed hours, including idle time, not missing days.

    A comparable interval contributes to the 24h block containing its end. Forecasts
    train on the preceding 3h only. Compare to the closest reading within 10 minutes
    of the horizon, adjusting elapsed time to that reading to avoid clock skew.
    """
    result = dict(habitRate=None, days=0, errors=[dict(hours=h, n=0, mae=None) for h in HORIZONS])
    if not _number(now) or not 0 < now < 253402214400:
        return result
    by_time = {s["at"]: s for s in samples or () if _sample(s) and now-7*DAY <= s["at"] <= now}
    times = sorted(by_time)
    if len(times) < 2:
        return result
    series = [by_time[t] for t in times]
    minutes = minutes or series[-1]["minutes"]
    starts = [0]
    days = set()
    used = elapsed = 0.0
    for i, (a, b) in enumerate(zip(series, series[1:]), 1):
        same = _same(a, b)
        starts.append(starts[-1] if same else i)
        gap = b["at"] - a["at"]
        if same and gap <= DAY and b["minutes"] == minutes:
            days.add(int((now-b["at"]) // DAY))
            used += b["used"] - a["used"]
            elapsed += gap
    result["days"] = len(days)
    if len(days) >= 2 and elapsed > 0:
        rate = used*HOUR/elapsed
        if _number(rate):
            result["habitRate"] = rate

    # Hourly anchors avoid giving busy periods additional votes. No future
    # observation participates in the fit, even on either side of a reset.
    anchor = datetime.fromtimestamp(now).replace(minute=0, second=0, microsecond=0).timestamp()
    errors = {h: [] for h in HORIZONS}
    for offset in range(1, 7*24+1):
        tick = anchor - offset*HOUR
        i = bisect_right(times, tick)-1
        if i < 0 or tick-times[i] > NEAR or series[i]["minutes"] != minutes:
            continue
        first = max(starts[i], bisect_left(times, tick-3*HOUR))
        fit = insights.estimate(series[first:i+1], tick)
        if not fit or not fit["rate"] or fit["exhaustion"] <= tick:
            continue
        for h in HORIZONS:
            target = tick + h*HOUR
            if target > now or target >= fit["reset"]:
                continue
            j = bisect_left(times, target)
            closest = min((k for k in (j-1, j) if 0 <= k < len(times)), key=lambda k: abs(times[k]-target))
            if (abs(times[closest]-target) > NEAR or starts[closest] != starts[i]
                    or not _same(series[i], series[closest])):
                continue
            predicted = min(100, fit["used"] + fit["rate"]*(times[closest]-fit["at"])/HOUR)
            errors[h].append(abs(predicted-series[closest]["used"]))
    for entry in result["errors"]:
        values = errors[entry["hours"]]
        if values:
            entry.update(n=len(values), mae=sum(values)/len(values))
    return result


def describe(quota, stats, now):
    """Indicative scenarios, not probabilities. Extrapolated times can exceed reset.

    The budget is remaining percentage points per hour until reset. Ranges use
    ± one historical mean absolute error after at least five matching forecasts.
    """
    result = dict(budget=None, confidence="none", risk="unknown", current=None, half=None,
                  habit=None, ranges=[])
    if (not _number(now) or not _sample(quota) or quota.get("stale")
            or not 0 <= now-quota["at"] <= 1200 or now >= quota["reset"]):
        return result
    at, reset, left = quota["at"], quota["reset"], quota.get("left")
    if not _number(left) or not 0 <= left <= 100 or abs(100-quota["used"]-left) > 1e-6:
        return result
    result["budget"] = left*HOUR/(reset-at)
    if left == 0:
        result["risk"] = "empty"
        return result
    stats = stats if isinstance(stats, dict) else {}

    def exhaustion(rate):
        if _number(rate) and rate > 0:
            value = at + left*HOUR/rate
            if _number(value) and now < value < 253402214400:
                return value
        return None

    if _number(stats.get("days")) and stats["days"] >= 2:
        result["habit"] = exhaustion(stats.get("habitRate"))
    rate, period = quota.get("rate"), quota.get("period")
    current = exhaustion(rate)
    if current is None or not _number(period) or not 1800 <= period <= 3*HOUR:
        return result
    risk = "high" if current < reset else "medium" if rate >= .8*result["budget"] else "low"
    result.update(current=current, half=exhaustion(rate/2), risk=risk, confidence="low")
    errors = {e["hours"]: e for e in stats.get("errors") or ()
              if isinstance(e, dict) and e.get("hours") in HORIZONS
              and _number(e.get("n")) and e["n"] >= MIN_ERRORS
              and _number(e.get("mae")) and 0 <= e["mae"] <= 100}
    if period >= HOUR and 1 in errors and errors[1]["mae"] <= 5:
        result["confidence"] = "medium"
    if period >= 2*HOUR and all(h in errors and errors[h]["n"] >= 12 and errors[h]["mae"] <= 2
                                for h in HORIZONS):
        result["confidence"] = "high"
    for h in HORIZONS:
        target = now + h*HOUR
        if target >= reset:
            continue
        point = max(0.0, left-rate*(target-at)/HOUR)
        item = dict(hours=h, left=point, low=None, high=None)
        if h in errors:
            mae = errors[h]["mae"]
            item.update(low=max(0, point-mae), high=min(left, point+mae))
        result["ranges"].append(item)
    return result
