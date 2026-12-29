"""Local project and conversation actions. No arbitrary URLs or database writes."""
from __future__ import annotations

from collections import Counter
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path, PureWindowsPath
from uuid import UUID

import model_switch
import projects
from name_suggestions import suggest_project, suggest_thread
from usage import Rollout, STALE

ARCHIVE_LIMIT = 20


class Unavailable(Exception):
    pass


class RenameDisabled(Exception):
    """The local dashboard was started without Codex rename permission."""


class ArchiveDisabled(Exception):
    """The local dashboard was started without archiving permission."""


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value and bool(UUID(value).int)
    except ValueError:
        return False


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise ValueError
    if any(not ch.isprintable() for ch in value):
        raise ValueError
    return value.strip()


def _main_thread(thread):
    source = thread.get("source")
    return not (thread.get("agentRole") or thread.get("agentNickname") or thread.get("parentThreadId")
                or (isinstance(source, dict) and ("subAgent" in source or "subagent" in source))
                or thread.get("model") == "codex-auto-review")


def _sync(kind, identity, before, after):
    def apply(call):
        project = kind == "project"
        field = "projectId" if project else "threadId"
        param = {field: identity}

        def read():
            if project:
                obj = call("project/read", param)["project"]
            else:
                obj = call("thread/read", {**param, "includeTurns": False})["thread"]
                if (not _main_thread(obj)
                        or any(p.casefold() == "archived_sessions" for p in PureWindowsPath(obj.get("path") or "").parts)):
                    raise model_switch.RpcError("该会话不能改名，请在 Codex 中核对。")
            if obj.get("id") != identity or "name" not in obj:
                raise model_switch.RpcError("客户端未返回匹配的名称记录。")
            return (obj.get("name") or "").strip()

        if read() != before:
            raise model_switch.RpcError("原名称已变化，请刷新后重新确认。")
        call("project/update" if project else "thread/name/set", {**param, "name": after})
        if read() != after:
            raise model_switch.RpcError("未能确认结果，请到 Codex 核对名称。")

    model_switch.rpc(apply)


def _sync_archive(home, identity, archived):
    params = {"threadId": identity}

    def apply(call):
        def read():
            thread = call("thread/read", {**params, "includeTurns": False})["thread"]
            if thread.get("id") != identity or not _main_thread(thread):
                raise model_switch.RpcError("主对话身份无法核对，请在 Codex 中确认。")
            status = thread.get("status")
            state = status.get("type") if isinstance(status, dict) else status
            if state not in (None, "notLoaded", "idle"):
                raise model_switch.RpcError("会话正在运行或状态未确认，已跳过。")
            try:
                path = Path(thread.get("path") or "").resolve(strict=True)
                root = path.relative_to(home.resolve()).parts[0]
            except (OSError, ValueError, IndexError, RuntimeError):
                raise model_switch.RpcError("会话记录路径无法核对，请在 Codex 中确认。") from None
            if root not in ("sessions", "archived_sessions") or not path.is_file():
                raise model_switch.RpcError("会话记录路径无法核对，请在 Codex 中确认。")
            return root == "archived_sessions", path

        before, path = read()
        if before == archived:
            raise model_switch.RpcError("归档状态已变化，请刷新后重新勾选。")
        if archived:
            stat = path.stat()
            if time.time() - stat.st_mtime < STALE:
                log = Rollout(path)
                log.read(stat)
                if log.agent or log.bad or (log.current and log.current.state == "running"):
                    raise model_switch.RpcError("会话正在运行或日志状态未确认，已跳过。")
        call("thread/archive" if archived else "thread/unarchive", params)
        after, _ = read()
        if after != archived:
            raise model_switch.RpcError("未能确认归档状态，请刷新列表核对。")

    model_switch.rpc(apply)


class Names:
    def __init__(self, home, state, *, allow_rename=False, allow_archive=False):
        self.home = home
        self.allow_rename = allow_rename
        self.allow_archive = allow_archive
        self.path = state.with_name("project-labels.json")
        self.lock = threading.Lock()
        self.tickets = {}
        self.archive_tickets = {}
        self.busy = set()
        self.aliases = {}
        try:
            config = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(config, dict):
                self.aliases = {k: _name(v) for k, v in config.items() if re.fullmatch(r"d-[a-f0-9]{16}", k)}
        except (OSError, ValueError):
            pass

    def decorate(self, rows):
        aliases = self.aliases
        for row in rows:
            key = row.get("projectKey")
            if key in aliases:
                row["project"] = aliases[key]
        return rows

    def _index(self):
        ids, native = {}, {}
        rows = projects.main_index(self.home, targets=ids, registered=native)
        if rows is None:
            raise Unavailable("本机索引暂不可用，请稍后再试。")
        counts = Counter(r["projectKey"] for r in rows)
        groups = {k: dict(key=k, name=n, count=counts[k], local=False) for k, (_, n) in native.items()}
        threads = {}
        for row in self.decorate(rows):
            key = row["key"]
            if _uuid(ids.get(key)):
                threads[key] = row
            group = row["projectKey"]
            if group.startswith("d-"):
                groups[group] = dict(key=group, name=row["project"], count=counts[group], local=True)
        return groups, threads, ids, native

    def catalog(self):
        groups, threads, _, _ = self._index()
        archived, _ = self._archived()
        return dict(projects=list(groups.values()), threads=list(threads.values()),
                    archivedThreads=archived, renameEnabled=self.allow_rename, archiveEnabled=self.allow_archive)

    def _archived(self):
        ids = {}
        rows = projects.main_index(self.home, targets=ids, archived=True)
        if rows is None:
            raise Unavailable("归档索引暂不可用，请稍后再试。")
        return [row for row in self.decorate(rows) if _uuid(ids.get(row["key"]))], ids

    def _preview(self, body):
        keys = body.get("keys")
        if (not isinstance(keys, list) or not 0 < len(keys) <= 64 or
                not all(isinstance(k, str) for k in keys)):
            raise ValueError
        _, threads, ids, _ = self._index()
        eligible = [ids[k] for k in dict.fromkeys(keys) if k in threads and not threads[k]["name"]]
        result = {}
        with projects._index(self.home) as db:
            if db is None:
                raise Unavailable("会话索引暂不可用。")
            sql = ("SELECT id, substr(first_user_message,1,4000) FROM threads "
                   "WHERE archived=0 AND trim(coalesce(name,''))='' AND id")
            for sid, text in projects._query(db, sql, eligible):
                key = sid[-12:]
                row = threads[key]
                result[key] = suggest_thread(text or "", row["project"], row["updated"])
        return dict(ok=True, suggestions=result)

    def _resolve(self, kind, key):
        groups, threads, ids, native = self._index()
        if kind == "thread" and key in threads:
            row = threads[key]
            return ids[key], row["name"], row, threads
        if kind == "project" and key in groups:
            row = groups[key]
            return native[key][0] if not row["local"] else None, row["name"], row, threads
        raise Unavailable("找不到对应的本机项目或主对话。请刷新后重试。")

    def _open(self, key):
        sid, _, _, _ = self._resolve("thread", key)
        if not _uuid(sid):
            raise Unavailable("无法核对对话身份。")
        url = "codex://threads/" + sid
        try:
            if hasattr(os, "startfile"):
                os.startfile(url)
            elif sys.platform == "darwin":
                subprocess.run(["/usr/bin/open", "-b", "com.openai.codex", url],
                               check=True, timeout=5, capture_output=True)
            else:
                raise Unavailable("本机打开对话支持 macOS 和 Windows。")
        except (OSError, subprocess.SubprocessError):
            raise Unavailable("未能唤起 Codex，请检查客户端的链接关联。") from None
        return dict(ok=True)

    def _prepare_archive(self, body):
        keys, archived = body.get("keys"), body.get("archived")
        if (set(body) != {"keys", "archived"} or not isinstance(keys, list)
                or not 0 < len(keys) <= ARCHIVE_LIMIT or not isinstance(archived, bool)
                or not all(isinstance(k, str) and re.fullmatch(r"[a-f0-9]{12}", k) for k in keys)
                or len(keys) != len(set(keys))):
            raise ValueError
        if archived:
            _, threads, ids, _ = self._index()
            available = set(threads)
        else:
            rows, ids = self._archived()
            available = {row["key"] for row in rows}
        if not available.issuperset(keys):
            raise Unavailable("部分对话或归档状态已变化，请刷新后重新勾选。")
        now = time.monotonic()
        with self.lock:
            self.archive_tickets = {token: entry for token, entry in self.archive_tickets.items()
                                    if entry[0] > now}
            tickets = {}
            for key in keys:
                if len(self.archive_tickets) >= 100:
                    self.archive_tickets.pop(next(iter(self.archive_tickets)))
                token = secrets.token_urlsafe(24)
                self.archive_tickets[token] = (now + 600, key, ids[key], archived)
                tickets[key] = token
        return dict(ok=True, tickets=tickets)

    def _apply_archive(self, body):
        if (set(body) != {"ticket", "confirm"} or body.get("confirm") is not True
                or not isinstance(body.get("ticket"), str)):
            raise ValueError
        with self.lock:
            entry = self.archive_tickets.pop(body["ticket"], None)
            if not entry or entry[0] <= time.monotonic():
                raise Unavailable("确认已失效，请重新勾选。")
            _, key, identity, archived = entry
            target = ("thread", key)
            if target in self.busy:
                raise Unavailable("此对话已有操作正在处理，请刷新后重试。")
            self.busy.add(target)
        try:
            _sync_archive(self.home, identity, archived)
            return dict(ok=True, archived=archived)
        finally:
            with self.lock:
                self.busy.discard(target)

    def _prepare(self, kind, key):
        identity, current, row, _ = self._resolve(kind, key)
        now = time.monotonic()
        ticket = secrets.token_urlsafe(24)
        with self.lock:
            self.tickets = {t: v for t, v in self.tickets.items() if v[0] > now}
            if len(self.tickets) >= 100:
                self.tickets.pop(next(iter(self.tickets)))
            self.tickets[ticket] = (now + 600, kind, key, identity, current)
        return dict(ok=True, ticket=ticket, name=current, local=identity is None,
                    writable=identity is None or self.allow_rename,
                    project=row.get("project", ""), count=row.get("count", 0))

    def _suggest(self, kind, key, identity, row, threads):
        if kind == "project":
            titles = [s["name"] for s in threads.values() if s["projectKey"] == key and s["name"]]
            value = suggest_project(titles, row["name"])
        else:
            if row["name"]:
                raise Unavailable("已有名称的对话只支持手动改名。")
            # The body is accessed only on a separate, explicit suggestion request.
            with projects._index(self.home) as db:
                if db is None:
                    raise Unavailable("未找到会话索引。")
                item = db.execute("SELECT substr(first_user_message,1,4000) FROM threads "
                                  "WHERE id=? AND archived=0 AND trim(coalesce(name,''))=''", (identity,)).fetchone()
            if item is None:
                raise Unavailable("对话状态已变化，请重新打开。")
            value = suggest_thread(item[0] or "", row["project"], row["updated"])
        if not value:
            raise Unavailable("可用关键词不足，请手动输入名称。")
        return dict(ok=True, suggestion=_name(value))

    def _save_alias(self, key, value):
        with self.lock:
            updated = {**self.aliases, key: value}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(updated, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            self.aliases = updated

    def perform(self, action, body):
        try:
            if action in ("prepare-archive", "archive"):
                if not self.allow_archive:
                    raise ArchiveDisabled
                return self._prepare_archive(body) if action == "prepare-archive" else self._apply_archive(body)
            if action == "preview-names":
                return self._preview(body)
            if action in ("open-thread", "prepare-name"):
                key = body.get("key")
                if not isinstance(key, str) or not 1 <= len(key) <= 32:
                    raise ValueError
                if action == "open-thread":
                    if set(body) != {"key"}:
                        raise ValueError
                    return self._open(key)
                return self._prepare(body.get("kind"), key)
            if action not in ("rename", "suggest-name") or not isinstance(body.get("ticket"), str):
                raise ValueError
            write = action == "rename"
            if write:
                if body.get("confirm") is not True:
                    raise ValueError
                new_name = _name(body.get("name"))
            with self.lock:
                token = body["ticket"]
                entry = self.tickets.pop(token, None) if write else self.tickets.get(token)
                if not entry or entry[0] <= time.monotonic():
                    raise Unavailable("确认已失效，请重新打开改名窗口。")
                _, kind, key, expected_id, current = entry
                # Suggestion tickets also work in read-only mode. Only aliases are local.
                if write and expected_id is not None and not self.allow_rename:
                    raise RenameDisabled
                if (kind, key) in self.busy:
                    raise Unavailable("正在更新该名称，请稍后再试。")
                if write:
                    self.busy.add((kind, key))
            try:
                identity, previous, row, threads = self._resolve(kind, key)
                if identity != expected_id or previous != current:
                    raise Unavailable("原名称或目标已变化，请刷新后重新确认。")
                if not write:
                    return self._suggest(kind, key, identity, row, threads)
                if current == new_name:
                    return dict(ok=True, name=current)
                if identity is None:
                    self._save_alias(key, new_name)
                else:
                    _sync(kind, identity, current, new_name)
                return dict(ok=True, name=new_name)
            finally:
                if write:
                    with self.lock:
                        self.busy.discard((kind, key))
        except (Unavailable, model_switch.RpcError) as exc:
            return dict(ok=False, error=str(exc))
        except (OSError, sqlite3.Error):
            return dict(ok=False, error="本机索引或对话设置不可用，请刷新核对。")
