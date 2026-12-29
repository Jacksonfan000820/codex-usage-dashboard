"""Local reset observations. Notifications are opt-in per channel and never sent by the store."""
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading


DEFAULTS = dict(notify=True, toast=True, sound=True, cycle=False, flash=True)
MESSAGES = {"early": "检测到主窗口额度提前重置", "cycle": "主窗口额度已按周期重置"}


def _number(x):
    return (type(x) is int and abs(x) < 2**63) or (type(x) is float and math.isfinite(x))


def _sample(row):
    if not isinstance(row, dict):
        return None
    at, reset, used, minutes = (row.get(key) for key in ("at", "reset", "used", "minutes"))
    if (not all(_number(x) for x in (at, reset, used)) or not 0 < at < reset
            or not 0 <= used <= 100 or type(minutes) is not int or minutes <= 0):
        return None
    return dict(at=at, reset=reset, used=used, minutes=minutes)


def _classify(old, new):
    if not old or old["minutes"] != new["minutes"]:
        return None
    # A clock tick or small changes to the server's estimate do not prove a reset.
    if new["reset"] - old["reset"] <= 30:
        return None
    if new["at"] >= old["reset"]:
        return "cycle"
    if old["reset"] - new["at"] > 30 and old["used"] - new["used"] >= 10:
        return "early"
    return None


class Reminders:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            obj = {}
        if not isinstance(obj, dict):
            obj = {}
        self.settings = DEFAULTS.copy()
        settings = obj.get("settings")
        if isinstance(settings, dict):
            self.settings.update({k: v for k, v in settings.items()
                                  if k in DEFAULTS and type(v) is bool})
        self.sample = _sample(obj.get("sample"))
        self.retired = _sample(obj.get("retired"))
        history = obj.get("history")
        self.history = []
        if isinstance(history, list):
            for e in history:
                if (isinstance(e, dict) and e.get("kind") in ("early", "cycle")
                        and _number(e.get("at")) and isinstance(e.get("text"), str)):
                    self.history.append(dict(kind=e["kind"], at=e["at"], text=e["text"][:200]))
            self.history.sort(key=lambda e: e["at"], reverse=True)
            del self.history[100:]

    def snapshot(self):
        with self.lock:
            return dict(settings=self.settings.copy(), history=[e.copy() for e in self.history])

    def _save(self, sample, settings, history, *, replace_window=False):
        # Publish the new in-memory state only after atomic replacement succeeds.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        retired = self.sample if replace_window else self.retired
        payload = dict(sample=sample, retired=retired, settings=settings, history=history)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent,
                                             delete=False) as f:
                tmp = Path(f.name)
                json.dump(payload, f, ensure_ascii=False, allow_nan=False)
            os.replace(tmp, self.path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        self.sample, self.settings, self.history, self.retired = sample, settings, history, retired

    def update(self, changes):
        if not isinstance(changes, dict) or any(
                k not in DEFAULTS or type(v) is not bool for k, v in changes.items()):
            raise ValueError("仅支持已知提醒开关，值必须为布尔值")
        with self.lock:
            settings = self.settings | changes
            if settings != self.settings:
                self._save(self.sample, settings, self.history)
            return self.snapshot()

    @staticmethod
    def _accepts(old, prior, new):
        if not old or old["minutes"] != new["minutes"]:
            return True
        if new["at"] <= old["at"]:
            return new["at"] == old["at"] and new["reset"] == old["reset"]
        # A confirmed replacement retires its predecessor even across restarts.
        if (prior and prior["minutes"] == old["minutes"] and
                abs(new["reset"]-prior["reset"]) < abs(new["reset"]-old["reset"]) and
                abs(new["reset"]-prior["reset"]) < 120):
            return False
        # A week-long deadline may drift several minutes within the same window.
        tolerance = min(600, max(30, old["minutes"] * .06))
        if new["reset"] < old["reset"] - tolerance:
            return False
        return not (0 < old["reset"] - new["at"] <= 30 and new["reset"] > old["reset"] + 30)

    def accepts(self, new):
        return self._accepts(self.sample, self.retired, new)

    def timeline(self, samples):
        """Fold a batch in event order. A later report can already be obsolete."""
        old, prior = self.sample, self.retired
        valid, transitions = [], []
        unique = {s["at"]: s for s in samples}
        if old:
            unique[old["at"]] = old
        for at in sorted(unique):
            sample = unique[at]
            if old and at <= old["at"]:
                valid.append(sample)  # Training data, never advances the saved baseline.
                continue
            if not self._accepts(old, prior, sample):
                continue
            if _classify(old, sample):
                prior = old
                if self.sample:
                    transitions.extend((old, sample))
            valid.append(sample)
            old = sample
        return valid, transitions

    def observe(self, sample, now):
        new = _sample(sample)
        if not new or not _number(now) or new["at"] > now + 5:
            return None
        with self.lock:
            old = self.sample
            if old and new["at"] <= old["at"]:
                return None
            if not self.accepts(new):
                return None
            kind = _classify(old, new)
            history = self.history
            event = None
            if kind and (not history or new["at"] > history[0]["at"]):
                event = dict(kind=kind, at=new["at"], text=MESSAGES[kind])
                history = [event.copy(), *history[:99]]
            self._save(new, self.settings, history, replace_window=bool(kind))
            return event


# The PowerShell source is constant. No event, path, or user text becomes code.
_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text>Codex 用量看板</text><text/></binding></visual><audio silent="true"/></toast>')
$xml.GetElementsByTagName('text').Item(1).InnerText = $env:CODEX_RESET_NOTICE
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def _toast(message):
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    encoded = base64.b64encode(_TOAST.encode("utf-16le")).decode("ascii")
    try:
        subprocess.Popen([str(ps), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                          "-EncodedCommand", encoded], env=dict(os.environ, CODEX_RESET_NOTICE=message),
                         creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _sound():
    import winsound
    try:
        winsound.PlaySound("SystemNotification", winsound.SND_ALIAS | winsound.SND_ASYNC)
    except (RuntimeError, OSError):
        pass


def alert(event, settings):
    if os.name != "nt" or not event or not settings.get("notify"):
        return
    kind = event.get("kind")
    if kind not in ("early", "cycle") or (kind == "cycle" and not settings.get("cycle")):
        return
    if settings.get("sound"):
        _sound()
    if settings.get("toast"):
        _toast(MESSAGES[kind])
