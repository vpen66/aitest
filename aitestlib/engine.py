"""引擎：连接、注入、证据收集、动作执行。

一行心智模型：**动作是意图（点/填/选/开行/提交），回读是结构化文本，验证靠常驻证据。**
"""
from __future__ import annotations

import asyncio
from collections import deque
import json
import os
import time
from urllib.parse import urlsplit

from .cdp import Conn, pick_target
from .js import PAGE_JS
from .events import Events
from .live import Live, WATCH
from .vision import Vision
from .web_semantics import is_api_request

from .input_controls import InputControls, _same, _control_js
from .select_controls import SelectControls
from .navigation import Navigation, QUERY_NAMES, CANCEL_NAMES, SUBMIT_NAMES

__all__ = ['Engine', 'QUERY_NAMES', 'CANCEL_NAMES', 'SUBMIT_NAMES', 'is_static', 'pick_target', '_control_js', '_same']

STATIC_EXT = (".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".gif", ".woff", ".woff2", ".ico", ".map")


def is_static(url: str) -> bool:
    path = url.split("?")[0]
    return any(path.endswith(ext) for ext in STATIC_EXT)


class Engine(InputControls, SelectControls, Navigation):
    def __init__(self, endpoint: str, target: dict):
        self.events = Events()
        self.live = Live()
        self.vision = Vision(self.live)
        self.acceptance = None
        self._watch_script = None
        self._large_bodies = deque()
        self.endpoint = endpoint
        self.target = target
        self.conn: Conn | None = None
        self._ws = None
        self._ctx = None
        self.requests: list[dict] = []
        self._by_id: dict[str, dict] = {}
        self.console: list[dict] = []
        self.record_events: list[dict] = []
        self.component_used: list[dict] = []
        self.component_misses: list[dict] = []
        self.auth: tuple[str, str] | None = None
        self._pump_task = None
        self._body_tasks: set[asyncio.Task] = set()

    # ---------- 生命周期 ----------
    async def open(self, inject: bool = True):
        from websockets.asyncio.client import connect

        self._ctx = connect(self.target["webSocketDebuggerUrl"], max_size=64 * 1024 * 1024, open_timeout=5)
        self._ws = await self._ctx.__aenter__()
        self.conn = Conn(self._ws)
        try:
            await self._prepare(inject)
        except (Exception, asyncio.CancelledError):
            await self.close()
            raise
        return self

    async def _prepare(self, inject: bool):
        await self.conn.call("Page.enable", timeout=3)
        await self.conn.call("Runtime.enable", timeout=3)
        await self.conn.call("Network.enable", timeout=3)
        self._pump_task = asyncio.create_task(self._pump())
        if os.environ.get("AITEST_EMULATE_FOCUS", "1") != "0":
            try:
                # 浏览器被遮挡时，页面动画和真实输入可能一起被节流。
                if await self.ev("document.hidden"):
                    await self.conn.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=1)
            except (RuntimeError, asyncio.TimeoutError):
                pass
        if inject:
            try:
                await self.conn.call("Runtime.addBinding", {"name": "__aitWake"}, timeout=2)
                script = await self.conn.call('Page.addScriptToEvaluateOnNewDocument', {'source': WATCH}, timeout=2)
                self._watch_script = script.get('identifier')
            except (RuntimeError, asyncio.TimeoutError):
                pass
            await self.ensure(force=True)

    async def wait_change(self, seconds):
        await self.events.wait(seconds)

    async def close(self):
        """关连接：先把自家任务收干净，再把残留任务全部取消，避免 CLI 退出时挂住。"""
        if self.vision.active:
            try:
                await self.vision.stop(self.conn)
            except (OSError, RuntimeError, asyncio.TimeoutError):
                pass
        if self.conn and not self.conn.closed:
            try:
                if self._watch_script:
                    await self.conn.call('Page.removeScriptToEvaluateOnNewDocument',
                                         {'identifier': self._watch_script}, timeout=1)
            except (OSError, RuntimeError, asyncio.TimeoutError):
                pass
            try:
                await asyncio.wait_for(self.ev("window.__aitWatch?.()"), .3)
            except (OSError, RuntimeError, asyncio.TimeoutError):
                pass
        if self._pump_task:
            self._pump_task.cancel()
        if self.conn:
            self.conn.close()
        try:
            await asyncio.wait_for(self._ws.close(), timeout=2)
        except Exception:
            pass
        rest = [t for t in (self._pump_task, self.conn.reader if self.conn else None, *self._body_tasks)
                if t is not None and not t.done()]
        for t in rest:
            t.cancel()
        if rest:
            try:
                await asyncio.wait_for(asyncio.gather(*rest, return_exceptions=True), timeout=2)
            except Exception:
                pass

    # ---------- 基础 ----------
    async def ev(self, expr: str):
        r = await self.conn.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True, "userGesture": True},
        )
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            msg = (d.get("exception") or {}).get("description") or d.get("text") or "JS 异常"
            raise RuntimeError(f"页面脚本报错：{msg[:300]}")
        return r["result"].get("value")

    async def ensure(self, force: bool = False):
        if force:
            self.live.epoch += 1
            await self.ev(PAGE_JS + "\n;" + WATCH)
            return
        ok = await self.ev("!!window.__ait")
        if not ok:
            await self.ev(PAGE_JS + "\n;" + WATCH)

    async def dump(self) -> dict:
        await self.ensure()
        return json.loads(await self.ev("JSON.stringify(window.__ait.dump())"))

    async def live_sync(self):
        state = await self.ev('window.__aitWatch?.flush()')
        if not state:
            await self.ensure(force=True)
            state = await self.ev('window.__aitWatch?.flush()')
        if not state:
            raise RuntimeError('当前页面无法安装实时观察器')
        self.live.receive(state)
        if not self.live.state:
            raise RuntimeError('实时观察器未返回有效状态')
        return self.live.state

    async def find(self, query: str, limit: int = 12) -> dict:
        """搜索当前交互范围的可见控件，只返回命中的标签。"""
        if not query.strip() or not 1 <= limit <= 50:
            raise ValueError("find 需要非空关键词，limit 范围 1–50")
        await self.ensure()
        return await self.ev(f"window.__ait.searchControls({json.dumps(query, ensure_ascii=False)}, {limit})")

    async def table(self, query: str = "", *, selector: str | None = None,
                    scope: str = "auto", limit: int = 12) -> dict:
        if type(limit) is not int or not 0 <= limit <= 50:
            raise ValueError("table 的 limit 范围为 0–50")
        spec = {"query": query, "limit": limit, **self._control_scope(scope, selector)}
        await self.ensure()
        return await self.ev(f"window.__ait.tableRows({json.dumps(spec, ensure_ascii=False)})")

    @staticmethod
    def _control_scope(scope: str, selector: str | None) -> dict:
        if scope not in ("auto", "page", "layer"):
            raise ValueError("scope 支持 auto、page 或 layer")
        if selector is not None and (not isinstance(selector, str) or not selector.strip()):
            raise ValueError("selector 需要非空 CSS 选择器")
        return {"scope": scope, "selector": selector}

    async def state(self, mark: int | None = None) -> dict:
        """一行状态：路由 / 层标题 / 提示语 / 本步写请求。

        和 dump 的区别是**不跑自定义字段发现**（`controls()`，大页面 0.6s 级）。
        动作后确认「有没有生效」只需要这几项，不必整页回读。
        """
        await self.ensure()
        raw = await self.ev("""
        (() => {
          const A = window.__ait;
          const L = A.layer();
          const pick = s => [...new Set(A.query(document, s).filter(e => A.rendered(e)).map(e => A.txt(e)).filter(Boolean))];
          const notices = A.notices();
          return JSON.stringify({
            route: A.route(),
            origin: location.origin,
            layer_open: !!L,
            layer_buttons: L ? A.query(L, A.ROLES.button).filter(e => A.rendered(e)).map(e => A.acc(e)) : [],
            layer: L ? A.layerTitle(L) : '',
            errors: pick('.ant-form-item-explain-error, .el-form-item__error').slice(0, 3),
            notifications: notices.notifications.slice(0, 3),
            messages: notices.messages.slice(0, 3),
            tooltips: A.tooltips()
          });
        })()
        """)
        out = json.loads(raw or "{}")
        if mark is not None:
            out["writes"] = [f"{r['method']} {urlsplit(r['url']).path}" for r in self.writes_since(mark)]
        return out

    async def upload(self, label: str, path: str, selector: str | None = None) -> dict:
        """选择本地文件。应用上传结果由场景 wait_for 验证。"""
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(path):
            raise ValueError(f"测试附件不存在：{path}")
        await self.ensure()
        target = (f"(() => {{ const hits = document.querySelectorAll({json.dumps(selector)}); return hits.length === 1 ? hits[0] : null; }})()" if selector else f"""(() => {{
          const field = window.__ait.field({json.dumps(label, ensure_ascii=False)});
          if (!field) return null;
          if (field.control && field.control.matches('input[type=file]')) return field.control;
          const files = field.item?.querySelectorAll('input[type=file]');
          return files?.length === 1 ? files[0] : null;
        }})()""")
        result = await self.conn.call("Runtime.evaluate", {
            "expression": f"(() => {{ const el = {target}; return el?.matches('input[type=file]') ? el : null; }})()",
            "objectGroup": "aitest-upload",
        })
        object_id = result.get("result", {}).get("objectId")
        if not object_id or result.get("exceptionDetails"):
            raise RuntimeError(f"找不到唯一的文件控件「{label or selector}」；可用 selector 指定 input[type=file]")
        try:
            await self.conn.call("DOM.setFileInputFiles", {"objectId": object_id, "files": [path]})
        finally:
            try:
                await self.conn.call("Runtime.releaseObject", {"objectId": object_id}, timeout=1)
            except Exception:
                pass
        return {"file": os.path.basename(path)}

    async def shot(self, path: str, selector: str | None = None) -> str:
        """截图：默认整屏；给 selector 时只截该元素（验证码、图表这类小目标）。"""
        params: dict = {"format": "png", "fromSurface": True}
        if selector:
            raw = await self.ev(f"""(() => {{
              const e = document.querySelector({json.dumps(selector)});
              if (!e) return '';
              e.scrollIntoView({{block: 'center', inline: 'center'}});
              const r = e.getBoundingClientRect();
              return JSON.stringify({{x: r.left, y: r.top, width: r.width, height: r.height}});
            }})()""")
            box = json.loads(raw) if raw else None
            if not box:
                raise RuntimeError(f"找不到元素「{selector}」")
            if box["width"] < 1 or box["height"] < 1:
                raise RuntimeError(f"元素「{selector}」尺寸为 0，截不到")
            params["clip"] = {"x": box["x"], "y": box["y"],
                              "width": box["width"], "height": box["height"], "scale": 1}
        r = await self.conn.call("Page.captureScreenshot", params)
        import base64

        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))
        return path

    # ---------- 证据 ----------
    async def _pump(self):
        while True:
            try:
                msg = await self.conn.next_event(0.5)
            except asyncio.TimeoutError:
                continue
            except Exception:
                return
            try:
                self._on_event(msg)
            except Exception:
                pass

    def _on_event(self, msg: dict):
        m = msg.get("method")
        p = msg.get("params", {})
        if m == 'Page.screencastFrame':
            self.vision.push(self.conn, p)
        elif m == 'Runtime.bindingCalled' and p.get('name') == '__aitWake':
            self.events.notify()
            self.live.receive(p.get('payload'))
        elif m in ('Page.javascriptDialogOpening', 'Page.javascriptDialogClosed'):
            self.live.emit('dialog' if m.endswith('Opening') else 'dialog_closed')
        elif m in ('Page.loadEventFired', 'Page.navigatedWithinDocument', 'Page.frameNavigated'):
            self.events.notify()
            if m == 'Page.frameNavigated' and not p.get('frame', {}).get('parentId'):
                self.live.state = {}
                self.live.emit('navigation')
            elif m == 'Page.navigatedWithinDocument':
                self.live.emit('route', path=urlsplit(p.get('url', '')).path[:200])
        if m == "Runtime.bindingCalled" and p.get("name") == "__aitRecordEvent":
            try:
                event = json.loads(p.get("payload", ""))
                if isinstance(event, dict):
                    self.record_events.append(event)
            except ValueError:
                pass
        elif m == "Network.requestWillBeSent":
            req = p.get("request", {})
            url = req.get("url", "")
            rec = {
                "id": p.get("requestId"),
                "ts": round(time.time(), 3),
                "method": req.get("method"),
                "url": url,
                "post": "" if self.acceptance else (req.get("postData") or "")[:4000],
                "status": None,
                "resp": None,
                "started_at": time.monotonic(),
                "finished": False,
                "resource_type": p.get("type"),
            }
            previous = self._by_id.get(rec["id"])
            if previous and not previous["finished"]:
                previous.update(finished=True, status=p.get("redirectResponse", {}).get("status"))
            rec['post_truncated'] = bool(self.acceptance and req.get('postData')) or len(req.get('postData') or '') > 4000
            self.requests.append(rec)
            self.live.network(rec)
            self.events.notify(network=True)
            self._by_id[p.get("requestId")] = rec
            for k in (req.get("headers") or {}):
                lk = k.lower()
                if lk == "authorization":
                    self.auth = (k, "")
        elif m == "Network.responseReceived":
            rec = self._by_id.get(p.get("requestId"))
            if rec:
                rec["status"] = p.get("response", {}).get("status")
        elif m in ("Network.loadingFinished", "Network.loadingFailed"):
            rec = self._by_id.get(p.get("requestId"))
            if rec is not None:
                self.events.notify(network=True)
                rec["finished"] = True
                rec["ms"] = round((time.monotonic() - rec["started_at"]) * 1000)
                if m == "Network.loadingFailed":
                    rec["network_error"] = p.get("errorText") or "加载失败"
                elif is_api_request(rec):
                    task = asyncio.create_task(self._fetch_body(p.get("requestId"), rec))
                    self._body_tasks.add(task)
                    task.add_done_callback(self._body_tasks.discard)
                self.live.network(rec, done=True)
        elif m == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails", {})
            text = (d.get("exception") or {}).get("description") or d.get("text") or ""
            if text:
                self.console.append({"type": "exception", "text": text[:300], "ts": round(time.time(), 3)})
        elif m == "Runtime.consoleAPICalled" and p.get("type") in ("error", "warning"):
            text = " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))
            if text:
                self.console.append({"type": p["type"], "text": text[:300], "ts": round(time.time(), 3)})

    async def _fetch_body(self, rid: str, rec: dict):
        try:
            r = await self.conn.call("Network.getResponseBody", {"requestId": rid}, timeout=10)
            body = r.get("body") or ""
            if self.acceptance:
                from .network_fields import sanitized_body
                body = sanitized_body(body) if not r.get('base64Encoded') else '<unavailable>'
            # 保留普通报告的截断边界；仅为最近 16 个较长的 JSON 维护有界内存。
            if 3000 < len(body) <= 256_000 and not r.get("base64Encoded"):
                if len(self._large_bodies) >= 16:
                    old = self._large_bodies.popleft()
                    old["resp"] = old["resp"][:3000]
                    old["resp_truncated"] = True
                self._large_bodies.append(rec)
            rec["resp_truncated"] = len(body) > 256_000 or bool(r.get("base64Encoded"))
            rec["resp"] = body[:3000] if rec["resp_truncated"] else body
        except Exception:
            rec["resp"] = "<unavailable>"
        finally:
            self.events.notify(network=True)

    def mark(self) -> int:
        return len(self.requests)

    def since(self, mark: int, api_only: bool = True) -> list[dict]:
        out = self.requests[mark:]
        if api_only:
            out = [r for r in out if is_api_request(r) or not is_static(r["url"])]
        return out

    def writes_since(self, mark: int) -> list[dict]:
        return [r for r in self.since(mark) if r["method"] not in ("GET", "OPTIONS", "HEAD")]

    def network(self, mark: int = 0, *, method: str = "", path: str = "",
                status: int | None = None, limit: int = 12, fields=None, origin=None, request_id=None, view=None):
        from .web_semantics import http_origin
        if view not in (None, 'schema', 'fields', 'summary') or view == 'summary' and fields is not None:
            raise ValueError('network.view 支持 summary、schema 或 fields。summary 不接受 fields')
        if fields is not None or view in ('schema','fields'):
            from .network_fields import response_fields
            if request_id:
                hits = [r for r in self.requests[mark:] if r.get('id')==request_id and is_api_request(r)]
                if len(hits)==1:
                    rec = hits[0]
                    path = path or urlsplit(rec['url']).path
                    method = method or rec['method']
                    if status is None:
                        status = rec.get('status')
                elif not path:
                    return {'state':'ambiguous' if hits else 'not_captured','request_id':request_id,'fields':{}}
            if view=='fields' and fields in (None,[]):
                view,fields = 'schema',None
            return response_fields(self.requests[mark:], method=method or 'GET', path=path, fields=fields, view=view,
                                   status=200 if status is None else status, origin=origin, request_id=request_id)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("network 的 limit 范围为 1–50")
        records = []
        for request in reversed(self.since(mark)):
            parsed = urlsplit(request["url"])
            if parsed.scheme not in ("https", "http") or (path and parsed.path != path):
                continue
            if (method and request["method"] != method.upper()) or (status is not None and request.get("status") != status):
                continue
            if (origin and http_origin(request['url']) != origin) or (request_id and request.get('id') != request_id):
                continue
            records.append({"method": request["method"], "path": parsed.path, "status": request.get("status"),
                            **({'blocked':True} if request.get('blocked') else {}),
                            'request_id': request.get('id'), 'origin': http_origin(request['url']),
                            "ms": request.get("ms"), "finished": bool(request.get("finished")),
                            "error": request.get("network_error")})
            if len(records) == limit:
                break
        if len(records) == 1 and view in (None, 'summary') and records[0].get('request_id') and records[0].get('status') is not None:
            rec = records[0]
            try:
                from .network_fields import response_fields
                detail = response_fields(self.requests[mark:], method=rec['method'], path=rec['path'],
                                         status=rec['status'], request_id=rec['request_id'], view='schema')
                if detail.get('state') == 'ready':
                    rec['response_schema'] = detail.get('schema', {})
                    rec['response_schema_truncated'] = bool(detail.get('schema_truncated'))
                raw = next((item for item in self.requests[mark:] if item.get('id') == rec['request_id']), None)
                if raw:
                    from .data_ledger import _readback_preview
                    rec['response_fields'] = _readback_preview(raw, limit=20)
            except (ValueError, TypeError, RecursionError):
                pass
        return records
