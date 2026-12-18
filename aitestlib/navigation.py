from __future__ import annotations

import asyncio
import json
import time
from urllib.parse import urljoin, urlsplit

from .web_semantics import http_origin, is_api_request

SUBMIT_NAMES = ("保存", "确定", "确认", "提交", "保 存", "确 定",
                "Save", "Submit", "Confirm", "OK", "Create", "Update", "Apply")
CANCEL_NAMES = ("取消", "关闭", "取 消", "关 闭", "Cancel", "Close", "Dismiss")
QUERY_NAMES = ("查询", "搜索", "筛选", "查 询", "Search", "Filter", "Query", "Apply")
_KEY_CODES = {"Backspace": 8, "Tab": 9, "Enter": 13, "Escape": 27, "Space": 32,
              "PageUp": 33, "PageDown": 34, "End": 35, "Home": 36, "ArrowLeft": 37,
              "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40, "Delete": 46}


class Navigation:
    async def open_row(self, row_text: str, action: str) -> dict:
        return await self.click(action, row=row_text)

    async def wait_layer(self, timeout: float = 3.0) -> bool:
        """等顶层抽屉/弹窗出现、数据加载完、内容不再变化。

        抽屉里的数据常是异步拉的：只在"层出现了"就点，会打空（额度设置这类区块
        要等 overview 回来才渲染）。这里额外等网络安静 + 层内文本长度稳定。
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                ready = await self.ev("""(() => {
                    const layer = window.__ait?.layer();
                    return !!layer && !layer.querySelector('[aria-busy=true], .ant-spin-spinning, .el-loading-mask')
                      && !layer.getAnimations().some(a => a.playState === 'running');
                })()""")
            except RuntimeError:
                ready = False
            if ready and await self.wait_idle(end - time.monotonic(), .12, dom=True):
                return bool(await self.ev("!!window.__ait?.layer()"))
            await self.wait_change(.1)
        return False

    async def _click_any(self, names, scope: str = "layer") -> dict:
        for name in names:
            loc = await self.locate(name, role="button", scope=scope, strict=True)
            if not loc.get("err"):
                await self._mouse(loc["x"], loc["y"])
                return {"ok": True, "clicked": name}
        return {"err": "not-found"}

    async def submit(self) -> dict:
        await self.ensure()
        native = await self.ev("window.__ait.submitNames()")
        if len(native) == 1 and native[0]:
            return await self.click(native[0], role="button", scope="auto", strict=True)
        if native:
            raise RuntimeError("提交控件不唯一或无名称，请显式 click 指定控件")
        r = await self._click_any(SUBMIT_NAMES, scope="layer")
        if r.get("err"):
            r = await self._click_any(SUBMIT_NAMES, scope=None)
        if r.get("err"):
            raise RuntimeError("找不到提交按钮（保存/确定/确认/提交）")
        return r

    async def cancel(self) -> dict:
        """Legacy shorthand. A discard confirmation requires its own explicit action."""
        r = await self._click_any(CANCEL_NAMES, scope="layer")
        if r.get("err"):
            await self.press("Escape")
        return r

    async def press(self, key: str):
        if not isinstance(key, str) or key not in _KEY_CODES and key != "Shift+Tab":
            raise ValueError(f"不支持按键「{key}」，可用：{', '.join(_KEY_CODES)}、Shift+Tab")
        shift = key == "Shift+Tab"
        code = "Tab" if shift else key
        event = {"key": " " if code == "Space" else code, "code": code,
                 "windowsVirtualKeyCode": _KEY_CODES[code], "modifiers": 8 if shift else 0}
        if code in ("Enter", "Space"):
            # 真实按键带文本：搜索框这类按 keypress 提交的组件认 text 才触发提交。
            event["text"] = "\r" if code == "Enter" else " "
        await self.conn.call("Input.dispatchKeyEvent", {**event, "type": "keyDown"})
        up = {key: value for key, value in event.items() if key != "text"}
        await self.conn.call("Input.dispatchKeyEvent", {**up, "type": "keyUp"})

    async def goto(self, target: str, settle: float | None = None, *, reload: bool = True) -> dict:
        await self.ensure()
        hash_only = False
        if target.startswith(("#", "/", "http://", "https://", "file://")):
            if target.startswith("//"):
                raise ValueError("跨站导航请显式写完整 URL")
            current = await self.ev("location.href") or ""
            expected = target if target.startswith("http") else urljoin(current, target)
            if not reload and current == expected:
                return await self.ev("({route: window.__ait.route(), title: document.title})")
            # 只改 #hash 的路由不换文档，不能按"新文档"等；同 URL 赋值会真的重载，要等。
            hash_only = current != expected and current.split("#")[0] == expected.split("#")[0]
            await self.ev("window.__nav = Math.random()")
            await self.ev(f"(() => {{ location.href = {json.dumps(target)}; return true; }})()")
            # 等新文档接管：location.href 赋值是异步的，旧文档此刻仍是 complete，
            # 直接回读会把"旧文档的坐标"发给已替换的渲染进程，合成点击就被丢掉。
            end = time.time() + 5
            while time.time() < end and not hash_only:
                try:
                    if await self.ev("window.__nav") is None:
                        break
                except RuntimeError:
                    pass
                await asyncio.sleep(0.05)
        else:
            for role in ("menuitem", "tab", "link"):
                result = await self.click(target, role=role, strict=True, required=False)
                if not result.get("err"):
                    break
                if result["err"] != "not-found":
                    raise RuntimeError(f"无法导航到「{target}」（{result['err']}）")
            else:
                raise RuntimeError(f"找不到导航入口「{target}」")
        if settle:
            await asyncio.sleep(settle)
        end = time.time() + 5
        while time.time() < end:
            try:
                if await self.ev("document.readyState") == "complete":
                    break
            except RuntimeError:
                pass
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("导航超时，文档未就绪")
        if not hash_only:
            await self.ensure(force=True)
        if settle is None:
            await self.wait_idle(1.2, .12, dom=True)
        return await self.ev("({route: window.__ait.route(), title: document.title})")

    async def reload(self):
        """显式重载当前页面并等待新文档接管，供 goto 的 no-op 同 URL 语义使用。"""
        await self.ensure()
        await self.ev("window.__nav = Math.random()")
        await self.conn.call("Page.reload")
        end = time.time() + 5
        while time.time() < end:
            try:
                if await self.ev("window.__nav") is None:
                    break
            except RuntimeError:
                pass
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("刷新超时，文档未完成接管")
        end = time.time() + 5
        while time.time() < end:
            try:
                if await self.ev("document.readyState") == "complete":
                    break
            except RuntimeError:
                pass
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("刷新超时，文档未就绪")
        await self.ensure(force=True)
        return await self.ev("({route: window.__ait.route(), title: document.title})")

    async def wait_idle(self, timeout: float = 3.0, quiet: float = .35, *, dom=False):
        start = time.monotonic()
        while True:
            now = time.monotonic()
            remaining = start + timeout - now
            pending = any(not r.get("finished") and r.get("resource_type") in (None, "XHR", "Fetch", "Document")
                          for r in self.requests)
            stable = max(start, self.events.network_at, self.events.dom_at if dom else 0)
            delay = stable + quiet - now
            if not pending and delay <= 0:
                return True
            if remaining <= 0:
                return False
            await self.wait_change(min(remaining, .25 if pending else delay))

    # ---------- 接口直连 ----------
    async def _api_at(self, origin: str, method: str, path: str, body: dict | None) -> dict:
        options = {"method": method.upper(), "redirect": "error", "credentials": "same-origin"}
        if body is not None:
            options["headers"] = {"Content-Type": "application/json"}
            options["body"] = json.dumps(body, ensure_ascii=False)
        js = f"""
        (async () => {{
          const r = await fetch({json.dumps(origin + path)}, {json.dumps(options)});
          const text = await r.text();
          return JSON.stringify({{status: r.status, body: text.slice(0, 200000), origin: {json.dumps(origin)}}});
        }})()
        """
        return json.loads(await self.ev(js))

    async def api(self, method: str, path: str, body: dict | None = None,
                  base: str | None = None) -> dict:
        parsed = urlsplit(path)
        if (not path.startswith("/") or path.startswith("//") or parsed.scheme or parsed.netloc
                or parsed.fragment or "#" in path or "\\" in path or any(ord(c) < 32 for c in path)):
            raise ValueError("path 必须是 / 开头的站内路径，可附查询参数")
        if base is not None:
            parts = urlsplit(base)
            origin = http_origin(base)
            if (not origin or parts.path not in ("", "/") or parts.query or parts.fragment
                    or "\\" in base or any(c.isspace() for c in base)):
                raise ValueError("base 必须是单一 HTTP(S) origin，不带路径、查询或账号")
        else:
            origins = {http_origin(r["url"]) for r in self.requests if is_api_request(r)
                       and urlsplit(r["url"]).path == parsed.path}
            if len(origins) != 1:
                raise RuntimeError(f"无法唯一确定 {parsed.path} 的接口来源，请显式指定 base")
            origin = origins.pop()
        return await self._api_at(origin, method, path, body)
