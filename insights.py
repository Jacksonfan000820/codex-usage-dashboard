"""Account quota samples are independent of local token counts."""
from datetime import date, datetime, timedelta
from statistics import median


COMPARISON_DAYS = 7
MIN_DAYS = 3
NORMAL_MARGIN = 20


def primary_sample(limits, at):
    if not isinstance(limits, dict):
        return None
    if limits.get("limit_id", limits.get("limitId")) not in ("codex", None):
        return None
    primary = limits.get("primary") or {}
    try:
        used = float(primary.get("used_percent", primary.get("usedPercent")))
        reset = int(primary.get("resets_at", primary.get("resetsAt")))
        minutes = int(primary.get("window_minutes", primary.get("windowDurationMins")))
        if 0 <= used <= 100 and minutes > 0 and 0 < at < reset:
            return dict(at=at, reset=reset, minutes=minutes, used=used)
    except (TypeError, ValueError, OverflowError, AttributeError):
        pass
    return None


def estimate(samples, now):
    """A recent percentage-point slope, never a token-to-quota conversion."""
    if not samples:
        return None
    # A persisted baseline and the last live sample can represent one observation.
    samples = list({s["at"]: s for s in samples}.values())
    latest = max(samples, key=lambda x: x["at"])
    left = 100 - latest["used"]
    out = dict(latest, left=left, rate=None, exhaustion=None, stale=now-latest["at"] > 1200)
    if out["stale"] or latest["reset"] <= now or left <= 0:
        return out
    recent = sorted((s for s in samples if s["minutes"] == latest["minutes"]
                     and abs(s["reset"]-latest["reset"]) < 120
                     and s["at"] >= latest["at"]-10800), key=lambda x: x["at"])
    diff = latest["used"]-recent[0]["used"]
    period = latest["at"]-recent[0]["at"]
    if len(recent) >= 3 and period >= 1800 and diff >= 2 and all(
            a["used"] <= b["used"]+1 for a, b in zip(recent, recent[1:])):
        rate = diff * 3600 / period
        out.update(rate=rate, period=period, exhaustion=latest["at"]+3600*left/rate)
    return out


def ranking(daily, day):
    totals = [n for n in daily.values() if n > 0]
    value = daily.get(day, 0)
    lower = sum(n < value for n in totals)
    other = len(totals)-1
    return dict(days=len(totals), lower=lower,
                position=1+sum(n > value for n in totals) if value else None,
                percentile=100*lower/other if value and other > 0 else None)


def _health(buckets):
    """Each day has one vote. Cached input counts once, including in the total."""
    rows, series = [], []
    for key, (given, cached, output, count) in buckets.items():
        total = given + output
        series.append(dict(day=key.isoformat(), total=total or None))
        rows.append(dict(total=total, uncached=max(0, given-cached), output=output,
                         cacheRate=100*cached/given if given else None, responses=count))
    current = rows.pop()
    history = [r for r in rows if r["total"]]
    typical = None
    change = None
    level = "insufficient" if current["total"] else "empty"
    if len(history) >= MIN_DAYS:
        typical = {}
        for field in current:
            values = [r[field] for r in history if r[field] is not None]
            typical[field] = median(values) if len(values) >= MIN_DAYS else None
        if current["total"]:
            base = typical["total"]
            change = (current["total"]-base)*100/base
            level = ("heavy" if change > NORMAL_MARGIN else
                     "light" if change < -NORMAL_MARGIN else "normal")
    return dict(current=current, median=typical, count=len(history), change=change,
                level=level, series=series, minDays=MIN_DAYS, margin=NORMAL_MARGIN)


def analyze(logs, day, now, span=7):
    hi = datetime.combine(day+timedelta(days=1), datetime.min.time()).timestamp()
    until = min(now, hi)
    daily = {day-timedelta(days=i): 0 for i in range(span)}
    cutoff = datetime.combine(min(daily), datetime.min.time()).timestamp() if span else 0
    # Ranking includes the selected day. Health needs seven additional calendar days.
    buckets = {day-timedelta(days=i): [0, 0, 0, 0] for i in range(COMPARISON_DAYS, -1, -1)}
    start = min(cutoff, datetime.combine(min(buckets), datetime.min.time()).timestamp())
    wall_time = datetime.fromtimestamp(now).time()
    ends = {d: datetime.combine(d, wall_time).timestamp() for d in buckets} if now < hi else {}
    hour = quarter = 0
    samples = []
    for log in logs:
        samples.extend(r for r in log.limits if now-10800 <= r["at"] <= now+5)
        for turn in log.turns:
            if turn.last < start or turn.start >= hi:
                continue
            for ts, _, _, _, values in turn.samples:
                if not start <= ts < hi or ts > now:
                    continue
                key = date.fromtimestamp(ts)
                if key in buckets and (not ends or ts <= ends[key]):
                    row = buckets[key]
                    row[0] += values[0]
                    row[1] += values[1]
                    row[2] += values[2]
                    row[3] += 1
                if ts < cutoff:
                    continue
                n = values[0] + values[2]
                if ts >= until-3600:
                    hour += n
                if ts >= until-900:
                    quarter += n
                daily[key] = daily.get(key, 0) + n
    days = [dict(day=d.isoformat(), total=daily[d]) for d in sorted(daily, reverse=True)]
    return dict(hour=hour, quarter=quarter, daily=days, span=span,
                rank=ranking(daily, day), health=_health(buckets)), samples
