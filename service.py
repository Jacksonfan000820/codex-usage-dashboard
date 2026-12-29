"""Runtime shared by the local web UI and the background reminder."""
import secrets
import threading
import time
from datetime import date

import forecast
import insights
import model_switch
from naming import Names
import reminders
from usage import Monitor, Rollout


class Board:
    def __init__(self, home, state, *, allow_switch=False, allow_rename=False, allow_archive=False):
        self.monitor = Monitor(home)
        self.allow_switch = allow_switch
        self.names = Names(self.monitor.home, state, allow_rename=allow_rename, allow_archive=allow_archive)
        self.lock = threading.Lock()
        self.alerts = reminders.Reminders(state)
        self.tickets = {}
        self.changing = set()
        self.official = []
        self.last_check = state.with_name("official-at.txt")
        self.checked_at = None
        self.account_status = "local"
        self.saving = True
        self.backlog = {}
        self.loader = None
        self.validation = None
        self.validation_window = None
        self.validated_at = 0

    def record(self, sample):
        try:
            event = self.alerts.observe(sample, time.time())
            self.saving = True
            if event:
                reminders.alert(event, self.alerts.snapshot()["settings"])
        except OSError:
            self.saving = False

    def _preload(self):
        # Read cold histories outside the board lock. Never replace a newer foreground read.
        while True:
            with self.lock:
                if not self.backlog:
                    self.loader = None
                    return
                path, root = self.backlog.popitem()
                if path in self.monitor.files:
                    continue
            try:
                if not path.resolve().is_relative_to(root):
                    continue
                log = Rollout(path)
                log.read(path.stat())
            except (OSError, ValueError, RuntimeError):
                with self.lock:
                    self.monitor.retry.add(path)
            else:
                with self.lock:
                    self.monitor.files.setdefault(path, log)

    def _quota(self, now, observe=False):
        samples, transitions = self.alerts.timeline(self.monitor.recent_limits + self.official)
        if observe:
            for point in transitions:
                self.record(point)
        return insights.estimate(samples, now)

    def snapshot(self, day, preview=False, *, span=7, progressive=False):
        with self.lock:
            result = self.monitor.snapshot(day, span=span, defer=progressive or preview, preview=preview)
            now = result["now"]
            observe = day == date.today()
            latest = self._quota(now, observe)
            if observe and latest:
                self.record(latest)
            if preview:
                return result
            self.names.decorate(result["sessions"])
            window = latest["minutes"] if latest else None
            if window != self.validation_window:
                self.validation = None
            if self.monitor.pending:
                self.backlog.update(self.monitor.pending)
                if self.loader is None:
                    self.loader = threading.Thread(target=self._preload, daemon=True)
                    self.loader.start()
            elif self.validation is None or now-self.validated_at >= 300:
                series = self.monitor.week_limits + self.official
                if latest:
                    series.append(latest)
                self.validation = forecast.history(series, now, minutes=window)
                self.validation_window = window
                self.validated_at = now
            projections = forecast.describe(latest, self.validation, now)
            result.update(forecast=projections, validation=self.validation)
            result.update(quota=latest, accountStatus=self.account_status, alerts=self.alerts.snapshot(),
                          checkedAt=self.checked_at,
                          saving=self.saving, models=model_switch.MODELS, switchEnabled=self.allow_switch,
                          renameEnabled=self.names.allow_rename)
            self.tickets = {k:v for k,v in self.tickets.items() if v[0]>now}
            for s in result["sessions"]:
                if not self.allow_switch:
                    s["canSwitch"] = False
                    continue
                if s["canSwitch"]:
                    sid, expected = self.monitor.targets[s["key"]]
                    if sid in self.changing:
                        s["canSwitch"] = False
                        continue
                    token = secrets.token_urlsafe(24)
                    s["ticket"] = token
                    self.tickets[token] = (now+120, sid, expected, s["currentEffort"])
            return result

    def change(self, body):
        if not self.allow_switch:
            raise PermissionError("Model changes are disabled")
        ticket, model = body.get("ticket"), body.get("model")
        if not isinstance(ticket, str) or model not in model_switch.MODELS or body.get("confirm") is not True:
            raise ValueError
        effort = body.get("effort")
        if "effort" in body and (not isinstance(effort, str) or effort not in model_switch.EFFORTS):
            raise ValueError
        with self.lock:
            found = self.tickets.pop(ticket, None)
            if not found or found[0] < time.time() or found[1] in self.changing:
                return dict(ok=False, error="确认已失效，请重新选择会话。")
            _, sid, expected, previous = found
            self.tickets = {k:v for k,v in self.tickets.items() if v[1] != sid}
            self.changing.add(sid)
        try:
            if effort is not None:
                return model_switch.change(sid, expected, model, expected_effort=previous, effort=effort)
            return model_switch.change(sid, expected, model)
        finally:
            with self.lock:
                self.changing.discard(sid)

    def poll_account(self):
        try:
            result = model_switch.rpc(lambda call: call("account/rateLimits/read", {}))
            bucket = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits")
            sample = insights.primary_sample(bucket, time.time())
            if not sample:
                raise ValueError
            with self.lock:
                if self.alerts.accepts(sample):
                    self.official = [*self.official[-1007:], sample]
                self.record(sample)
                self.account_status = "official"
                self.checked_at = sample["at"]
                self.last_check.write_text(str(self.checked_at), encoding="ascii")
        except (model_switch.RpcError, ValueError, AttributeError, OSError):
            self.account_status = "failed"

    def run(self, use_account=False):
        next_poll = 0
        # Restarting the local app should not trigger another account check inside 10 minutes.
        if use_account and self.alerts.sample:
            try:
                previous = float(self.last_check.read_text(encoding="ascii"))
                age = time.time() - previous
                if 0 <= age < 600:
                    self.checked_at = previous
                    self.account_status = "official"
                    next_poll = time.monotonic() + 600 - age
            except (OSError, ValueError):
                pass
        while True:
            if use_account and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 600
                self.poll_account()
            try:
                self.snapshot(date.today(), preview=True)
            except (OSError, ValueError, RuntimeError):
                self.saving = False
            time.sleep(max(0, min(60, next_poll-time.monotonic())) if use_account else 60)
