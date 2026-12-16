"""CDP 传输层：单读者模型（一个协程读 socket，按 id 回填 future，其余进队列）。"""
from __future__ import annotations

import asyncio
import errno
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

LEGACY_ENDPOINT = "http://127.0.0.1:9222"
DEFAULT_ENDPOINT = os.environ.get("AITEST_ENDPOINT") or LEGACY_ENDPOINT


class CDPError(RuntimeError):
    """可直接展示给 CLI/MCP 用户的 CDP 诊断。"""


class CDPPermissionError(CDPError):
    pass


class CDPUnavailable(CDPError):
    """调试端点或目标页尚未就绪，可以在执行动作前有限重试。"""


def transport_error(endpoint: str, error: OSError) -> CDPError:
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if (isinstance(reason, PermissionError) or getattr(reason, "errno", None) in
            (errno.EPERM, errno.EACCES, 10013)):
        return CDPPermissionError(
            f"当前进程无权连接 CDP 端点 {endpoint}（{reason}）。"
            "请允许本次 aitest 命令访问浏览器调试端口，再直接运行目标 batch 或 run。"
            "可用 aitest env --offline 查看候选端点。")
    return CDPUnavailable(f"连不上 CDP 端点 {endpoint}（{error}）。"
                    "检查浏览器调试端口，或用 --endpoint / AITEST_ENDPOINT 指定。")


def list_targets(endpoint: str = DEFAULT_ENDPOINT, *, timeout: float = 5) -> list[dict]:
    """列出浏览器的调试目标。"""
    try:
        with urllib.request.urlopen(f"{endpoint}/json/list", timeout=timeout) as r:
            targets = json.load(r)
    except OSError as error:
        raise transport_error(endpoint, error) from None
    except ValueError:
        raise CDPError(f"{endpoint} 未返回有效的 CDP 标签页列表。") from None
    if not isinstance(targets, list) or any(not isinstance(t, dict) or not isinstance(t.get("type"), str)
                                            for t in targets):
        raise CDPError(f"{endpoint} 未返回有效的 CDP 标签页列表。")
    return targets


def page_targets(targets: list[dict], match: str | None = None) -> list[dict]:
    pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
             and str(t.get("url") or "").startswith(("http://", "https://", "file://"))]
    return [t for t in pages if match in (t["url"] + str(t.get("title") or ""))] if match else pages


def pick_target(endpoint: str = DEFAULT_ENDPOINT, match: str | None = None, *, targets: list[dict] | None = None):
    """按 url/title 子串挑一个页面目标。"""
    available = list_targets(endpoint) if targets is None else targets
    targets = page_targets(available, match)
    if not targets:
        avail = [(t.get("url") or "")[:90] for t in available if t.get("type") == "page"]
        hint = ("当前可选页面：\n  - " + "\n  - ".join(avail)) if avail else "浏览器里还没有 http(s) 页面"
        raise CDPUnavailable(
            f"没有匹配的页面标签（match={match!r}）。{hint}\n"
            f"用 `aitest open <url>` 打开目标站点，或用 --match 指定 url/title 子串。")
    if len(targets) > 1:
        print(f"note: {len(targets)} 个标签页匹配 match={match!r}，选中第一个；"
              f"用 --match 排除其它页：", file=sys.stderr)
        for t in targets[:5]:
            print(f"  - {t.get('url', '')[:100]}", file=sys.stderr)
    return targets[0]


def new_target(endpoint: str = DEFAULT_ENDPOINT, url: str = "about:blank") -> dict:
    """新开一个标签页并返回目标信息（Chrome 111+ 要求 PUT）。"""
    req = urllib.request.Request(f"{endpoint}/json/new?{urllib.parse.quote(url, safe='')}", method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)
    except OSError as error:
        raise transport_error(endpoint, error) from None


class Conn:
    """一条 WebSocket 连接；所有 recv 都在同一个任务里完成。"""

    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.events: asyncio.Queue = asyncio.Queue(maxsize=20000)
        self.closed = False
        self.on_timing = None
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                mid = msg.get("id")
                if mid is not None and mid in self.pending:
                    fut = self.pending.pop(mid)
                    if not fut.done():
                        fut.set_result(msg)
                elif msg.get("method"):
                    try:
                        self.events.put_nowait(msg)
                    except asyncio.QueueFull:
                        pass
        except Exception:
            pass
        finally:
            self.closed = True
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("CDP 连接已关闭"))

    async def call(self, method: str, params: dict | None = None, timeout: float = 20):
        if self.closed:
            raise RuntimeError("CDP 连接已关闭")
        self.seq += 1
        mid = self.seq
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        started = time.monotonic()
        try:
            await self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            try:
                msg = await asyncio.wait_for(fut, timeout)
            except asyncio.TimeoutError:
                raise CDPError(f"CDP {method} 超过 {timeout:g} 秒未响应") from None
        finally:
            self.pending.pop(mid, None)
            if not fut.done():
                fut.cancel()
            if self.on_timing:
                self.on_timing(method, time.monotonic() - started)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error'].get('message')}")
        return msg.get("result", {})

    async def next_event(self, timeout: float):
        return await asyncio.wait_for(self.events.get(), timeout)

    def close(self):
        try:
            self.reader.cancel()
        except Exception:
            pass
