"""Read Codex rollouts incrementally. Keep numeric samples in memory only."""
from __future__ import annotations

import json
import re
import insights
import projects
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

METRICS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
# Skip bulky content records only when the usual field order is recognizable.
# Unfamiliar layouts fall through to the JSON parser.
SKIP = re.compile(rb'^\{"timestamp":"[^"]+",(?:"ordinal":\d+,)?"type":(?:"response_item"|"compacted"|"world_state"|"token_usage_record"|'
                  rb'"event_msg","payload":\{"type":"(?:item_completed|raw_response_completed|user_message|agent_message)")')
STALE = 300


def boundary(day):
    return datetime.combine(day, datetime.min.time()).timestamp()


def tokens(data):
    if not data:
        return None
    return tuple(max(0, int(data.get(k) or 0)) for k in METRICS)


def delta(previous, info):
    """Count a cumulative snapshot once. Cached input and reasoning are subsets."""
    current = tokens(info.get("total_token_usage"))
    last = tokens(info.get("last_token_usage"))
    if current is None:
        return previous, None
    if current == previous:
        return previous, None
    if previous is None or current[0] < previous[0] or current[2] < previous[2]:
        # A resumed history may begin halfway through the session.
        step = last or current
    else:
        step = tuple(max(0, a - b) for a, b in zip(current, previous))
    return current, step if step[0] + step[2] else None


@dataclass
class Turn:
    key: str
    start: float
    last: float
    state: str = "running"
    end: float | None = None
    model: str = "未知模型"
    tier: str = "unknown"
    effort: str = ""
    samples: list = field(default_factory=list)

    def close(self, state, timestamp, duration_ms=None):
        self.state = state
        self.last = timestamp
        elapsed = self.start + duration_ms / 1000 if duration_ms else timestamp
        self.end = max(self.start, elapsed)

    def summary(self, lo, hi, now):
        live = self.state == "running" and now - self.last < STALE
        stop = self.end if self.end is not None else (now if live else self.last)
        if self.start >= hi or max(stop, self.last) < lo:
            return None
        state = self.state if not self.state == "running" or live else "idle"
        if stop >= hi or self.last >= hi:
            state = "continued"
        buckets = {}
        until = min(hi, now)
        for ts, model, tier, effort, counts in self.samples:
            if lo <= ts < hi and ts <= now:
                key = (model, tier, effort)
                row = buckets.setdefault(key, [0] * 7)
                for i, n in enumerate(counts):
                    row[i] += n
                row[4] += 1
                if ts >= until-1800:
                    row[5 if ts >= until-900 else 6] += counts[0] + counts[2]
        if not buckets:
            # No confirmed tokens: show only an actual live turn, never invent zero usage.
            if not (live and lo <= now < hi):
                return None
            buckets[self.model, self.tier, self.effort] = [0] * 7
        return dict(start=max(lo, self.start), updated=min(self.last, hi - .001),
                    seconds=max(0, min(stop, hi) - max(self.start, lo)),
                    status=state, parts=[
                        dict(model=m, tier=t, effort=e, input=a, cached=b, output=c,
                             reasoning=d, responses=n, recent=recent, prior=prior)
                        for (m, t, e), (a, b, c, d, n, recent, prior) in buckets.items()
                    ])


class Rollout:
    def __init__(self, path):
        self.path = path
        self.sid = path.stem[-36:]
        self.agent = False
        self.offset = 0
        self.stamp = None
        self.bad = 0
        self.previous = None
        self.limits = []
        self.turns = []
        self.current = None
        self.model = "未知模型"
        self.tier = "unknown"
        self.effort = ""
        self.first_meta = True
        self.fork_at = None
        self.replaying = False

    def read(self, stat):
        stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if stamp == self.stamp:
            return
        if self.stamp and (stat.st_ino != self.stamp[0] or stat.st_size <= self.stamp[1]):
            self.__init__(self.path)
        with self.path.open("rb", buffering=1024*1024) as stream:
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break  # Writer still appending the final record.
                self.offset += len(line)
                if SKIP.match(line):
                    continue
                try:
                    message = json.loads(line)
                    kind = message.get("type")
                    if kind not in ("event_msg", "session_meta", "turn_context"):
                        continue
                    stamp_s = datetime.fromisoformat(message["timestamp"].replace("Z", "+00:00"))
                    self.consume(kind, message["payload"], stamp_s.timestamp())
                except (KeyError, TypeError, ValueError, OverflowError, AttributeError, OSError):
                    self.bad += 1
        self.stamp = stamp

    def begin(self, key, ts):
        if self.current and self.current.state == "running":
            self.current.close("idle", self.current.last)
        self.current = Turn(key, ts, ts, model=self.model, tier=self.tier, effort=self.effort)
        self.turns.append(self.current)

    def consume(self, kind, data, ts):
        if kind == "session_meta":
            # Forks can embed another session's headers and old turn boundaries.
            if self.first_meta:
                self.first_meta = False
                self.sid = data.get("id") or self.sid
                source = data.get("source")
                self.agent = isinstance(source, dict) and "subagent" in source
                if data.get("forked_from_id"):
                    self.fork_at = ts
                    self.replaying = True
            return
        event = data.get("type") if kind == "event_msg" else kind
        if event == "task_started":
            start = float(data.get("started_at") or ts)
            if self.fork_at is not None and start < self.fork_at - 1:
                self.replaying = True
                return
            self.replaying = False
            self.begin(data.get("turn_id"), start)
            self.current.last = ts
            return
        if self.replaying:
            return
        turn = self.current
        if event in ("turn_context", "thread_settings_applied"):
            config = data if event == "turn_context" else data.get("thread_settings", {})
            self.model = config.get("model") or self.model
            self.effort = config.get("effort") or config.get("reasoning_effort") or self.effort
            if "service_tier" in config:
                tier = config["service_tier"]
                self.tier = {None: "standard", "default": "standard", "standard": "standard",
                             "priority": "fast", "fast": "fast", "ultra": "ultrafast",
                             "ultrafast": "ultrafast"}.get(tier, "unknown")
            if turn and turn.state == "running":
                turn.model, turn.effort, turn.tier = self.model, self.effort, self.tier
                turn.last = ts
        elif event == "token_count":
            sample = insights.primary_sample(data.get("rate_limits"), ts)
            if sample:
                self.limits.append(sample)
            if not data.get("info"):
                return
            self.previous, step = delta(self.previous, data["info"])
            if step is None:
                return
            if turn is None:
                self.begin(None, ts)
                turn = self.current
            turn.samples.append((ts, self.model, self.tier, self.effort, step))
            turn.last = ts
        elif event in ("task_complete", "turn_aborted", "task_aborted") and turn:
            if data.get("turn_id") and turn.key and turn.key != data["turn_id"]:
                return
            turn.close("done" if event == "task_complete" else "aborted", ts,
                       data.get("duration_ms"))


class Monitor:
    def __init__(self, home):
        self.home = home.resolve()
        self.files = {}
        self.targets = {}
        self.recent_limits = []
        self.week_limits = []
        self.pending = {}
        self.retry = set()

    def _scan(self, day, now, span, defer):
        # Allow the writer's mtime to lag past midnight on Windows.
        lookback = max(span, insights.COMPARISON_DAYS + 1)
        cutoff = boundary(day - timedelta(days=lookback)) if span else 0
        cutoff = min(cutoff, now-8*86400)
        early = boundary(day - timedelta(days=1))
        tomorrow = (day + timedelta(days=1)).isoformat()
        self.pending = {}
        present, by_id = set(), {}
        errors = 0
        found = False
        for folder in ("sessions", "archived_sessions"):
            root = self.home / folder
            resolved = root.resolve()
            if not root.is_dir() or not resolved.is_relative_to(self.home):
                continue
            found = True
            for p in root.rglob("rollout-*.jsonl"):
                present.add(p)
                try:
                    stat = p.stat()
                    if stat.st_mtime < cutoff:
                        continue
                    log = self.files.get(p)
                    if log is None or log.stamp != (stat.st_ino, stat.st_size, stat.st_mtime_ns):
                        # Only a read needs a fresh resolved-path check. A cache hit never opens p.
                        if not p.resolve().is_relative_to(resolved):
                            self.files.pop(p, None)
                            continue
                        selected_day = stat.st_mtime >= early and (
                            not p.name[8:12].isdigit() or p.name[8:18] <= tomorrow)
                        if (defer and log is None and not selected_day and
                                stat.st_mtime < now-86400 and p not in self.retry):
                            self.pending[p] = resolved
                            continue
                        self.retry.discard(p)
                        if log is None:
                            log = self.files[p] = Rollout(p)
                        log.read(stat)
                    prior = by_id.get(log.sid)
                    if not prior or prior.stamp[2] < log.stamp[2]:
                        by_id[log.sid] = log
                except OSError:
                    errors += 1
        for p in self.files.keys() - present:
            del self.files[p]
        return by_id, errors, found

    def snapshot(self, day, now=None, *, span=7, defer=False, preview=False):
        lo, hi = boundary(day), boundary(day + timedelta(days=1))
        by_id, errors, found = self._scan(day, time.time() if now is None else now, span, defer)
        now = time.time() if now is None else now
        if preview:
            self.recent_limits = [s for log in by_id.values() for s in log.limits
                                  if now-10800 <= s["at"] <= now+5]
            return dict(now=now)
        selected = {}
        for sid, log in by_id.items():
            errors += log.bad
            rows = []
            for i, turn in enumerate(log.turns):
                view = turn.summary(lo, hi, now)
                if view:
                    rows.append(dict(view, index=i))
            if rows:
                selected[sid] = rows
        labels = projects.describe(self.home, list(selected))
        self.targets = {}
        sessions = []
        for sid, rows in selected.items():
            log = by_id[sid]
            alias = ("子任务 " if log.agent else "未命名对话 · ") + sid[-4:].upper()
            meta = labels[sid]
            agent = log.agent or bool(meta["parent"]) or log.model == "codex-auto-review"
            key = sid[-12:]
            archived = "archived_sessions" in log.path.parts
            can_switch = (not agent and bool(re.fullmatch("[a-f0-9-]{36}", sid))
                          and not archived
                          and log.current is not None and log.current.state != "running"
                          and log.model.startswith("gpt-"))
            if can_switch:
                self.targets[key] = (sid, log.model)
            sessions.append(dict(key=key, **(meta | {"name": meta["name"] or alias}),
                                 agent=agent, archived=archived, turns=rows, canSwitch=can_switch,
                                 currentModel=log.model, currentEffort=log.effort))
        stats, self.recent_limits = insights.analyze(by_id.values(), day, now, span)
        stats["pending"] = len(self.pending)
        if self.pending or errors or not found:
            stats["health"] = None
        if self.pending:
            stats.update(rank=None, daily=[])
        else:
            self.week_limits = [s for log in by_id.values() for s in log.limits
                                if now-7*86400 <= s["at"] <= now]
        return dict(day=day.isoformat(), today=date.fromtimestamp(now).isoformat(), now=now,
                    available=found, skipped=errors, sessions=sessions, stats=stats)
