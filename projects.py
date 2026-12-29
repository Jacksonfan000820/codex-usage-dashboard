"""Resolve local project and thread display labels without returning paths or prompts."""
from __future__ import annotations

import hashlib
import ntpath
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path


def _short(value):
    if isinstance(value, str) and len(value) <= 90 and len(value.splitlines()) == 1:
        if not any(ord(c) < 32 for c in value):
            return value.strip()
    return ""


def _path(value):
    if not isinstance(value, str) or not value:
        return ""
    path = value.replace("/", "\\")
    if path[:8].casefold() == "\\\\?\\unc\\":
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    return ntpath.normpath(path).rstrip("\\")


def _key(kind, value):
    return kind + "-" + hashlib.blake2s(str(value).encode(), digest_size=8).hexdigest()


def _physical(path):
    # The desktop app can store a junction while the CLI stores its destination.
    if os.name == "nt" and re.match(r"^[A-Za-z]:\\", path):
        try:
            return _path(os.path.realpath(path))
        except (ValueError, OSError):
            pass
    return path


def _query(con, sql, ids):
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        yield from con.execute(sql + " IN (" + ",".join("?" * len(batch)) + ")", batch)


def _load(con, ids, labels):
    columns = {row[1] for row in con.execute("PRAGMA table_info(threads)")}
    if "id" not in columns:
        return
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    parents = {}
    if "thread_spawn_edges" in tables:
        sql = "SELECT child_thread_id, parent_thread_id FROM thread_spawn_edges WHERE child_thread_id"
        parents = dict(_query(con, sql, ids))
    fields = ",".join(k if k in columns else "NULL" for k in ("name", "model", "project_id", "cwd", "agent_role"))
    sql = f"SELECT id, {fields} FROM threads WHERE id"
    lookup = list(dict.fromkeys([*ids, *parents.values()]))
    threads = {sid: (_short(name), model, pid, _path(cwd), role)
               for sid, name, model, pid, cwd, role in _query(con, sql, lookup)}
    projects = {}
    if "projects" in tables:
        projects = {pid: _short(name) for pid, name in con.execute("SELECT id, name FROM projects")}
    roots = []
    if "project_roots" in tables:
        for pid, path in con.execute("SELECT project_id, path FROM project_roots"):
            base = _path(path)
            if base:
                roots.append((base.casefold() + "\\", pid, ntpath.basename(base)))
    roots.sort(key=lambda row: -len(row[0]))

    physical_roots = None
    physical_dirs = {}

    def registered(pid, cwd):
        nonlocal physical_roots
        if projects.get(pid):
            return projects[pid], _key("p", pid)
        current = cwd.casefold() + "\\"
        for prefix, root_id, leaf in roots:
            if current.startswith(prefix):
                title = projects.get(root_id) or _short(leaf)
                if title:
                    return title, _key("p", root_id)
        if not roots or not cwd:
            return None
        if physical_roots is None:
            physical_roots = [(_physical(prefix).casefold() + "\\", root_id)
                              for prefix, root_id, _ in roots]
        if cwd not in physical_dirs:
            physical_dirs[cwd] = _physical(cwd).casefold() + "\\"
        targets = {root_id for prefix, root_id in physical_roots if physical_dirs[cwd].startswith(prefix)}
        if len(targets) == 1:
            target = targets.pop()
            if projects.get(target):
                return projects[target], _key("p", target)

    roles = {"quality_reviewer": "质量复核", "test_verifier": "测试验证", "explorer": "调研",
             "code_mapper": "代码分析", "implementation_worker": "实现", "release_readiness": "发布检查",
             "requirements_analyst": "需求分析", "worker": "执行"}
    empty = ("", "", None, "", None)
    for sid, row in labels.items():
        name, model, pid, cwd, role = threads.get(sid, empty)
        parent = parents.get(sid) or ""
        pname, _, ppid, pcwd, _ = threads.get(parent, empty)
        if parent or model == "codex-auto-review":
            suffix = "自动审查" if model == "codex-auto-review" else roles.get(role, "子任务")
            detail = name if name and model != "codex-auto-review" else suffix + " " + sid[-4:].upper()
            name = ((pname[:72] or "未命名主对话") + " · " if parent else "") + detail
        row.update(name=name, parent=parent[-12:])
        project = registered(pid, cwd) or registered(ppid, pcwd)
        if project:
            row["project"], row["projectKey"] = project
        else:
            path = cwd or pcwd
            leaf = _short(ntpath.basename(path))
            if leaf and leaf not in (".", ".."):
                row.update(project=leaf, projectKey=_key("d", path.casefold()))


@contextmanager
def _index(home):
    candidates = [p for p in home.glob("state_*.sqlite")
                  if re.fullmatch(r"state_\d+\.sqlite", p.name) and not p.is_symlink()]
    if not candidates:
        yield None
        return
    path = max(candidates, key=lambda p: int(p.stem.split("_")[-1]))
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.2)) as con:
        yield con


def _labels(ids):
    return {sid: dict(name="", project="未归类", projectKey="unknown", parent="") for sid in ids}


def describe(home: Path, ids: list[str]) -> dict[str, dict]:
    labels = _labels(ids)
    if not ids:
        return labels
    try:
        with _index(home) as con:
            if con is not None:
                _load(con, ids, labels)
    except (OSError, sqlite3.Error):
        pass  # A temporarily unavailable index must not block usage data.
    return labels


def main_index(home: Path, *, targets=None, registered=None, archived=False) -> list[dict] | None:
    """Index metadata only. None means unavailable, distinct from no eligible threads."""
    try:
        with _index(home) as con:
            if con is None:
                return None
            con.execute("BEGIN")  # Keep the eligibility and label queries on one read snapshot.
            columns = {row[1] for row in con.execute("PRAGMA table_info(threads)")}
            if not {"id", "source", "archived", "updated_at"} <= columns:
                return None
            filters = ["archived=?", "source IN ('vscode','cli','exec','desktop','app-server')"]
            for field in ("agent_role", "agent_path", "agent_nickname"):
                if field in columns:
                    filters.append(f"COALESCE({field},'')=''")
            # User-created conversations can be attached to a project sibling without being subagents.
            if "attached_thread_parent_id" in columns:
                user = " OR thread_source='user'" if "thread_source" in columns else ""
                filters.append("(COALESCE(attached_thread_parent_id,'')=''"+user+")")
            if "model" in columns:
                filters.append("COALESCE(model,'')!='codex-auto-review'")
            fields = ",".join(k if k in columns else "NULL" for k in ("model", "reasoning_effort"))
            sql = (f"SELECT id,updated_at,{fields} FROM threads WHERE " + " AND ".join(filters)
                   + " ORDER BY updated_at DESC,id")
            rows = [r for r in con.execute(sql, (int(archived),)) if isinstance(r[0], str)
                    and re.fullmatch(r"[a-zA-Z0-9_-]{12,128}", r[0])]
            ids = [r[0] for r in rows]
            labels = _labels(ids)
            _load(con, ids, labels)
            if registered is not None and con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'").fetchone():
                for pid, name in con.execute("SELECT id, name FROM projects"):
                    if pid and _short(name):
                        registered[_key("p", pid)] = (pid, _short(name))
    except (OSError, sqlite3.Error):
        return None

    counts = Counter(sid[-12:] for sid in ids)
    result = []
    for sid, updated, model, effort in rows:
        meta = labels[sid]
        if meta["parent"] or counts[sid[-12:]] != 1:
            continue
        if targets is not None:
            targets[sid[-12:]] = sid
        model, effort = _short(model), _short(effort)
        result.append(dict(key=sid[-12:], name=meta["name"], project=meta["project"],
                           projectKey=meta["projectKey"],
                           currentModel=model if re.fullmatch(r"gpt-\d+(?:\.\d+)?(?:-[a-z0-9]+)*", model) else "",
                           effort=effort if re.fullmatch(r"[a-z]{1,20}", effort) else "",
                           updated=updated if isinstance(updated, int) and 0 <= updated < 253402300800 else 0))
    return result
