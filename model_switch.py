"""Run a short, local Codex app-server exchange for a confirmed model change."""
from concurrent.futures import Future
from contextlib import suppress
import itertools
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
from threading import Thread
from uuid import UUID

MODELS = ("gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra",
          "gpt-6.1-sol", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")


class RpcError(Exception):
    """Only display-safe messages may cross this boundary."""


def rpc(work, timeout=25):
    """Call trusted Python work(call) with a single deadline for the entire exchange."""
    exe = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if not exe and os.name == "nt":
        # The desktop app prepends its resources directory to PATH only for its own shells.
        ps = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            root = subprocess.check_output(
                [str(ps), "-NoProfile", "-NonInteractive", "-Command",
                 "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"],
                timeout=7, creationflags=subprocess.CREATE_NO_WINDOW, stderr=subprocess.DEVNULL,
                text=True).strip()
            binary = Path(root) / "app/resources/codex.exe"
            if root and binary.is_absolute() and binary.is_file():
                exe = str(binary)
        except (OSError, subprocess.SubprocessError):
            pass
    if not exe:
        raise RpcError("未找到本机 Codex 命令。")
    try:
        proc = subprocess.Popen(
            [exe, "app-server", "--listen", "stdio://"], shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise RpcError("无法启动本机 Codex 服务。") from None
    done = Future()
    ids = itertools.count(1)

    def send(msg):
        proc.stdin.write(json.dumps(msg).encode() + b"\n")
        proc.stdin.flush()

    def call(method, params):
        seq = next(ids)
        send({"id": seq, "method": method, "params": params})
        for line in proc.stdout:
            reply = json.loads(line)
            if "method" in reply or reply.get("id") != seq:
                continue
            if "error" in reply:
                if "active writer" in str(reply["error"]).lower():
                    raise RpcError("会话正被占用，请先结束当前任务并释放占用后再试。")
                raise RpcError("Codex 拒绝了操作，请核对会话状态和模型可用性。")
            return reply["result"]
        raise RpcError("本机 Codex 服务已断开，请刷新后核对。")

    def exchange():
        try:
            call("initialize", {"clientInfo": {"name": "codex_usage", "version": "1.0"},
                                "capabilities": {"experimentalApi": True}})
            send({"method": "initialized", "params": {}})
            done.set_result(work(call))
        except RpcError as exc:
            done.set_exception(exc)
        except Exception:
            done.set_exception(RpcError("无法读取 Codex 返回的数据，请刷新后核对。"))

    worker = Thread(target=exchange, daemon=True)
    try:
        worker.start()
        return done.result(timeout=timeout)
    except TimeoutError:
        raise RpcError("Codex 响应超时，请刷新核对后再试。") from None
    finally:
        if done.done():
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.stdin.close()
                proc.wait(timeout=1)
        if proc.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait(timeout=2)
        worker.join(timeout=1)
        if not worker.is_alive():
            with suppress(OSError):
                proc.stdin.close()
                proc.stdout.close()


def change(thread_id: str, expected_model: str, target: str, *,
           expected_effort: str | None = None, effort: str | None = None) -> dict:
    try:
        uid = UUID(thread_id) if isinstance(thread_id, str) else None
    except ValueError:
        uid = None
    if not uid or not uid.int or str(uid) != thread_id:
        return {"ok": False, "error": "会话标识无效。"}
    if (target not in MODELS or not isinstance(expected_model, str) or len(expected_model) > 64
            or not re.fullmatch(r"gpt-\d+(?:\.\d+)?(?:-[a-z0-9]+)*", expected_model)):
        return {"ok": False, "error": "模型名称无效或不受支持。"}
    combined = effort is not None or expected_effort is not None
    if combined and (expected_effort not in EFFORTS or effort not in EFFORTS
                     or (effort == "persistent" and target != "gpt-6.3-astra")
                     or (effort == "ultra" and target == "gpt-6-luna")):
        return {"ok": False, "error": "推理强度无效或目标模型不支持。"}

    def apply(call):
        def settings(thread):
            if thread.get("id") != thread_id:
                raise RpcError("会话不匹配，请刷新后核对。")
            source = thread.get("source")
            if (thread.get("parentThreadId") or thread.get("agentRole") or thread.get("agentNickname")
                    or isinstance(source, dict) and ("subAgent" in source or "subagent" in source)):
                raise RpcError("子任务不能单独切换。")
            if any(p.casefold() == "archived_sessions" for p in PureWindowsPath(thread.get("path") or "").parts):
                raise RpcError("会话已归档，无法切换。")
            status = thread.get("status")
            state = status.get("type") if isinstance(status, dict) else status
            if state not in (None, "notLoaded", "idle"):
                raise RpcError("会话正在运行或状态异常，已跳过。")
            return thread.get("model"), thread.get("reasoningEffort") if combined else None

        def read():
            return settings(call("thread/read", {"threadId": thread_id, "includeTurns": False})["thread"])

        original = (expected_model, expected_effort)
        desired = (target, effort)
        if read() != original:
            raise RpcError("当前设置已变化，请刷新后重新确认。")
        if desired == original:
            return desired
        resumed = call("thread/resume", {"threadId": thread_id, "excludeTurns": True})
        if settings(resumed["thread"]) != original:
            raise RpcError("会话恢复时设置已变化，请刷新后重新确认。")
        params = {"threadId": thread_id, "model": target}
        if combined:
            params["effort"] = effort
        call("thread/settings/update", params)
        actual = read()
        if actual != desired:
            raise RpcError("尚未确认新设置生效，请刷新核对。")
        return actual

    try:
        model, applied = rpc(apply)
        result = {"ok": True, "model": model}
        if combined:
            result["effort"] = applied
        return result
    except RpcError as exc:
        return {"ok": False, "error": str(exc)}
